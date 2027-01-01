"""Console application coordinator integrating Start, Lobby, and Table UIs (Epic #29)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
from typing import Any, Literal

from cardy.networking.shutdown import ShutdownMode
from cardy.ui.events import GameSessionUIResult, run_table_session
from cardy.ui.lobby_screen import LobbyScreenResult, run_lobby_screen
from cardy.ui.start_screen import (
    EngineFactory,
    StartScreenResult,
    run_start_screen,
)

InputFn = Callable[[str], str]
OutputFn = Callable[[str], Any]


def _validate_positive_finite(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0.0
    ):
        raise ValueError(f"{name} must be a positive finite number, got {value!r}.")
    return float(value)


def _cleanup_session(start_result: StartScreenResult) -> None:
    """Safely close the client, await GAME_OVER CLOSE drain if active, and stop server."""
    server = start_result.server
    if server is not None:
        # Take the host out of the game on this thread, before LEAVE is sent.
        try:
            player_id = start_result.client.player_id
            if player_id is not None:
                conn = server.get_connection_by_player(player_id)
                if conn is not None:
                    server.disconnect_connection(conn.conn_id)
        except Exception:
            pass

    try:
        start_result.client.close()
    except Exception:
        pass

    router = start_result.router
    if router is not None:
        coord = getattr(router, "game_over_coordinator", None)
        if coord is not None and coord.handled and coord.mode is ShutdownMode.CLOSE:
            try:
                coord.wait_for_shutdown(timeout=2.0)
            except Exception:
                pass

    if server is not None and server.is_running:
        server.stop()


@dataclass(slots=True)
class ConsoleAppResult:
    """Summary returned when a console application session completes."""

    mode: Literal["host", "join"] | None = None
    username: str | None = None
    player_id: str | None = None
    host: str | None = None
    port: int | None = None
    started: bool = False
    lobby_result: LobbyScreenResult | None = None
    table_result: GameSessionUIResult | None = None
    game_over: dict[str, Any] | None = None
    disconnected: bool = False
    quit_requested: bool = False


class CardyConsoleApp:
    """Coordinates Start Screen -> Lobby Screen -> Table Session with cleanup."""

    def __init__(
        self,
        *,
        engine_factory: EngineFactory | None = None,
        shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
        default_bind_host: str = "127.0.0.1",
        default_bind_port: int = 0,
        default_join_host: str | None = None,
        host_token: str | None = None,
        socket_timeout: float = 0.25,
        connect_timeout: float = 5.0,
        poll_timeout: float = 0.25,
        receive_timeout: float = 0.5,
        input_fn: InputFn = input,
        output_fn: OutputFn = print,
    ) -> None:
        if not callable(input_fn):
            raise TypeError("input_fn must be callable.")
        if not callable(output_fn):
            raise TypeError("output_fn must be callable.")

        self._poll_timeout = _validate_positive_finite("poll_timeout", poll_timeout)
        self._receive_timeout = _validate_positive_finite(
            "receive_timeout", receive_timeout
        )
        self._socket_timeout = _validate_positive_finite(
            "socket_timeout", socket_timeout
        )
        self._connect_timeout = _validate_positive_finite(
            "connect_timeout", connect_timeout
        )

        self._engine_factory = engine_factory
        self._shutdown_mode = shutdown_mode
        self._default_bind_host = default_bind_host
        self._default_bind_port = default_bind_port
        self._default_join_host = default_join_host
        self._host_token = host_token
        self._input_fn = input_fn
        self._output_fn = output_fn

    def run(self) -> ConsoleAppResult:
        """Execute one full Start -> Lobby -> Table console session."""
        start_result = run_start_screen(
            engine_factory=self._engine_factory,
            shutdown_mode=self._shutdown_mode,
            default_bind_host=self._default_bind_host,
            default_bind_port=self._default_bind_port,
            default_join_host=self._default_join_host,
            host_token=self._host_token,
            socket_timeout=self._socket_timeout,
            connect_timeout=self._connect_timeout,
            input_fn=self._input_fn,
            output_fn=self._output_fn,
        )
        if start_result is None:
            return ConsoleAppResult(quit_requested=True)

        try:
            player_id = start_result.client.player_id
            username = start_result.client.username or start_result.username

            lobby_result = run_lobby_screen(
                start_result.client,
                input_fn=self._input_fn,
                output_fn=self._output_fn,
                poll_timeout=self._poll_timeout,
            )
            if not lobby_result.started:
                return ConsoleAppResult(
                    mode=start_result.mode,
                    username=username,
                    player_id=player_id,
                    host=start_result.host,
                    port=start_result.port,
                    started=False,
                    lobby_result=lobby_result,
                    game_over=lobby_result.game_over,
                    disconnected=lobby_result.disconnected,
                    quit_requested=lobby_result.quit_requested,
                )

            table_result = run_table_session(
                start_result.client,
                input_fn=self._input_fn,
                output_fn=self._output_fn,
                initial_state=lobby_result.initial_state,
                receive_timeout=self._receive_timeout,
            )
            return ConsoleAppResult(
                mode=start_result.mode,
                username=username,
                player_id=player_id,
                host=start_result.host,
                port=start_result.port,
                started=True,
                lobby_result=lobby_result,
                table_result=table_result,
                game_over=table_result.game_over,
                disconnected=table_result.disconnected,
                quit_requested=table_result.quit_requested,
            )
        finally:
            _cleanup_session(start_result)


def run_app(
    *,
    engine_factory: EngineFactory | None = None,
    shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
    default_bind_host: str = "127.0.0.1",
    default_bind_port: int = 0,
    default_join_host: str | None = None,
    host_token: str | None = None,
    socket_timeout: float = 0.25,
    connect_timeout: float = 5.0,
    poll_timeout: float = 0.25,
    receive_timeout: float = 0.5,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
) -> ConsoleAppResult:
    """Run the interactive Windows console Cardy application."""
    app = CardyConsoleApp(
        engine_factory=engine_factory,
        shutdown_mode=shutdown_mode,
        default_bind_host=default_bind_host,
        default_bind_port=default_bind_port,
        default_join_host=default_join_host,
        host_token=host_token,
        socket_timeout=socket_timeout,
        connect_timeout=connect_timeout,
        poll_timeout=poll_timeout,
        receive_timeout=receive_timeout,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    return app.run()


__all__ = [
    "CardyConsoleApp",
    "ConsoleAppResult",
    "InputFn",
    "OutputFn",
    "run_app",
]

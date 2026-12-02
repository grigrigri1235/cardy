"""GAME_OVER event handling and clean session close/reset coordinator (Issue #28)."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
import logging
import math
import threading
import time
from typing import TYPE_CHECKING

from cardy.contracts.engine import (
    EngineResult,
    GameEngineProtocol,
    GamePhase,
    GameStateProtocol,
)
from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.lobby import LobbyManager
from cardy.networking.server import CardyServer

if TYPE_CHECKING:
    from cardy.networking.router import GameSessionRouter

logger = logging.getLogger(__name__)

EngineFactory = Callable[[], GameEngineProtocol]
ResetCallback = Callable[[GameEngineProtocol], None]


class ShutdownMode(str, Enum):
    """Lifecycle policy executed after broadcasting a ``GAME_OVER`` event."""

    CLOSE = "CLOSE"
    RESET = "RESET"
    KEEP_OPEN = "KEEP_OPEN"


def _validate_mode(mode: ShutdownMode | str) -> ShutdownMode:
    if isinstance(mode, ShutdownMode):
        return mode
    if isinstance(mode, str):
        try:
            return ShutdownMode(mode)
        except ValueError as exc:
            raise ValueError(f"Unsupported ShutdownMode: {mode!r}.") from exc
    raise ValueError(
        f"mode must be a ShutdownMode or valid mode string, got {type(mode).__name__}."
    )


def _validate_drain_delay(drain_delay: float) -> float:
    if (
        isinstance(drain_delay, bool)
        or not isinstance(drain_delay, (int, float))
        or not math.isfinite(drain_delay)
        or drain_delay < 0.0
    ):
        raise ValueError(
            f"drain_delay must be a non-negative finite number, got {drain_delay!r}."
        )
    return float(drain_delay)


class GameOverCoordinator:
    """Coordinates ``GAME_OVER`` broadcasts and clean session close or reset.

    Implements ``GameOverNotifier`` (``Callable[[EngineResult], None]``) so it
    can be attached directly to ``GameSessionRouter`` and/or passed to
    ``DisconnectCoordinator`` as ``game_over_handler``.
    """

    def __init__(
        self,
        server: CardyServer,
        lobby: LobbyManager,
        broadcaster: StateBroadcaster,
        mode: ShutdownMode | str = ShutdownMode.CLOSE,
        engine_factory: EngineFactory | None = None,
        on_reset: ResetCallback | None = None,
        drain_delay: float = 0.05,
    ) -> None:
        if server is None:
            raise ValueError("server must not be None.")
        if lobby is None:
            raise ValueError("lobby must not be None.")
        if broadcaster is None:
            raise ValueError("broadcaster must not be None.")
        if engine_factory is not None and not callable(engine_factory):
            raise TypeError("engine_factory must be callable or None.")
        if on_reset is not None and not callable(on_reset):
            raise TypeError("on_reset must be callable or None.")

        self._server = server
        self._lobby = lobby
        self._broadcaster = broadcaster
        self._mode = _validate_mode(mode)
        self._engine_factory = engine_factory
        self._on_reset = on_reset
        self._drain_delay = _validate_drain_delay(drain_delay)

        self._lock = threading.RLock()
        self._handled = False
        self._last_result: EngineResult | None = None
        self._router: GameSessionRouter | None = None
        self._shutdown_thread: threading.Thread | None = None
        self._close_pending = False
        self._close_done_event = threading.Event()

    @property
    def server(self) -> CardyServer:
        """Return the managed ``CardyServer`` instance."""
        return self._server

    @property
    def lobby(self) -> LobbyManager:
        """Return the managed ``LobbyManager`` instance."""
        return self._lobby

    @property
    def broadcaster(self) -> StateBroadcaster:
        """Return the ``StateBroadcaster`` used for ``GAME_OVER`` delivery."""
        return self._broadcaster

    @property
    def mode(self) -> ShutdownMode:
        """Return the configured ``ShutdownMode``."""
        with self._lock:
            return self._mode

    def set_mode(self, mode: ShutdownMode | str) -> None:
        """Update the configured ``ShutdownMode``."""
        resolved = _validate_mode(mode)
        with self._lock:
            self._mode = resolved

    @property
    def drain_delay(self) -> float:
        """Return the pre-close socket drain delay in seconds."""
        return self._drain_delay

    @property
    def engine_factory(self) -> EngineFactory | None:
        """Return the optional factory used to create fresh engines on reset."""
        return self._engine_factory

    @property
    def on_reset(self) -> ResetCallback | None:
        """Return the optional callback invoked with the fresh engine on reset."""
        return self._on_reset

    @property
    def handled(self) -> bool:
        """Return ``True`` if ``GAME_OVER`` has already been handled for the round."""
        with self._lock:
            return self._handled

    @property
    def last_result(self) -> EngineResult | None:
        """Return the ``EngineResult`` that triggered ``GAME_OVER`` for the round."""
        with self._lock:
            return self._last_result

    def attach_to_router(self, router: GameSessionRouter) -> None:
        """Attach ``handle_game_over`` as *router*'s ``game_over_notifier``.

        When using ``StateBroadcaster.attach_to_router(router)``, call
        ``coordinator.attach_to_router(router)`` afterward so ``GAME_OVER``
        events flow through this coordinator.
        """
        if router is None:
            raise ValueError("router must not be None.")
        with self._lock:
            self._router = router
        router.set_game_over_notifier(self.handle_game_over)

    def __call__(
        self,
        result: EngineResult,
        state: GameStateProtocol | None = None,
    ) -> None:
        """Invoke ``handle_game_over`` to satisfy ``GameOverNotifier``."""
        self.handle_game_over(result, state)

    def handle_game_over(
        self,
        result: EngineResult,
        state: GameStateProtocol | None = None,
    ) -> None:
        """Idempotently broadcast ``GAME_OVER`` and apply the configured shutdown mode."""
        if result is None:
            raise ValueError("result must not be None.")

        with self._lock:
            if self._handled:
                return
            self._handled = True
            self._last_result = result
            mode = self._mode
            drain_delay = self._drain_delay
            server_thread_close = mode is ShutdownMode.CLOSE and self._is_server_thread()
            if server_thread_close:
                existing = self._shutdown_thread
                if existing is None or not existing.is_alive():
                    self._close_pending = True
                    self._close_done_event.clear()

        scheduled_close = False
        try:
            resolved_state = state if state is not None else result.state
            self._lobby.set_phase(GamePhase.FINISHED)
            self._broadcaster.broadcast_game_over(result, resolved_state)

            if mode is ShutdownMode.KEEP_OPEN:
                return

            if mode is ShutdownMode.CLOSE:
                if server_thread_close or self._is_server_thread():
                    self._schedule_close(drain_delay=drain_delay)
                    scheduled_close = True
                else:
                    self.close_session(drain_delay=drain_delay)
                return

            if mode is ShutdownMode.RESET:
                self.reset_session(drain_delay=drain_delay)
        finally:
            if server_thread_close and not scheduled_close:
                with self._lock:
                    existing = self._shutdown_thread
                    if existing is None or not existing.is_alive():
                        self._close_pending = False
                        self._close_done_event.set()

    def close_session(self, *, drain_delay: float | None = None) -> None:
        """Cleanly close client connections and stop ``server``."""
        resolved_delay = (
            self._drain_delay
            if drain_delay is None
            else _validate_drain_delay(drain_delay)
        )
        if self._is_server_thread():
            self._schedule_close(drain_delay=resolved_delay)
            return

        with self._lock:
            shutdown_thread = self._shutdown_thread

        current = threading.current_thread()
        if (
            shutdown_thread is not None
            and shutdown_thread is not current
            and shutdown_thread.is_alive()
        ):
            shutdown_thread.join(timeout=5.0)
            try:
                if self._server.is_running:
                    self._server.stop()
            finally:
                with self._lock:
                    self._close_pending = False
                    self._close_done_event.set()
            return

        self._perform_close(drain_delay=resolved_delay)

    def wait_for_shutdown(self, timeout: float = 5.0) -> bool:
        """Wait for any scheduled asynchronous ``CLOSE`` shutdown to finish."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            thread = self._shutdown_thread
            close_pending = self._close_pending
            done_event = self._close_done_event

        current = threading.current_thread()
        if close_pending and (thread is None or thread is not current):
            if not done_event.wait(timeout=max(0.0, timeout)):
                return False
            with self._lock:
                thread = self._shutdown_thread

        if thread is not None and thread is not current:
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(timeout=remaining)
            return not thread.is_alive() and not self._server.is_running
        return not self._server.is_running

    def reset_session(
        self,
        new_engine: GameEngineProtocol | None = None,
        *,
        disconnect_clients: bool = True,
        drain_delay: float | None = None,
    ) -> GameEngineProtocol | None:
        """Reset lobby, client sockets, and engine state for a new game round."""
        resolved_delay = (
            self._drain_delay
            if drain_delay is None
            else _validate_drain_delay(drain_delay)
        )

        target_conn_ids: list[str] = []
        if disconnect_clients:
            target_conn_ids = [conn.conn_id for conn in self._server.connections]
            if resolved_delay > 0.0 and target_conn_ids:
                time.sleep(resolved_delay)

        with self._lock:
            resolved_engine = new_engine
            if resolved_engine is None and self._engine_factory is not None:
                resolved_engine = self._engine_factory()
            router = self._router
            on_reset = self._on_reset

        if disconnect_clients:
            for conn_id in target_conn_ids:
                self._server.disconnect_connection(
                    conn_id,
                    notify=False,
                    reason="session_reset",
                )

        if resolved_engine is not None and router is not None:
            self._assign_router_engine(router, resolved_engine)

        with self._lock:
            if disconnect_clients:
                self._lobby.reset(keep_players=False)
            else:
                self._lobby.reset(keep_players=True)
            self._handled = False
            self._last_result = None
            self._close_pending = False
            self._close_done_event.clear()
            if self._shutdown_thread is not None and not self._shutdown_thread.is_alive():
                self._shutdown_thread = None

        if resolved_engine is not None and on_reset is not None:
            on_reset(resolved_engine)

        return resolved_engine

    @staticmethod
    def _assign_router_engine(
        router: GameSessionRouter,
        engine: GameEngineProtocol,
    ) -> None:
        setter = getattr(router, "set_engine", None)
        if callable(setter):
            setter(engine)
            return
        router_lock = getattr(router, "_lock", None)
        if router_lock is not None:
            with router_lock:
                if hasattr(router, "_engine"):
                    router._engine = engine  # type: ignore[attr-defined]
        elif hasattr(router, "_engine"):
            router._engine = engine  # type: ignore[attr-defined]

    def _is_server_thread(self) -> bool:
        current = threading.current_thread()
        accept_thread = getattr(self._server, "_accept_thread", None)
        if accept_thread is current:
            return True
        for conn in self._server.connections:
            if conn.thread is current:
                return True
        return current.name.startswith("cardy-client-") or current.name.startswith(
            "cardy-server-accept-"
        )

    def _schedule_close(self, *, drain_delay: float) -> None:
        with self._lock:
            existing = self._shutdown_thread
            if existing is not None and existing.is_alive():
                return
            self._close_pending = True
            self._close_done_event.clear()
            thread = threading.Thread(
                target=self._close_worker,
                args=(drain_delay,),
                name="cardy-gameover-shutdown",
                daemon=True,
            )
            self._shutdown_thread = thread
            thread.start()

    def _close_worker(self, drain_delay: float) -> None:
        try:
            self._perform_close(drain_delay=drain_delay)
        except Exception:
            logger.exception("Unhandled error during scheduled GAME_OVER shutdown.")

    def _perform_close(self, *, drain_delay: float) -> None:
        try:
            if drain_delay > 0.0 and self._server.is_running:
                time.sleep(drain_delay)
            self._server.stop()
        finally:
            with self._lock:
                self._close_pending = False
                self._close_done_event.set()


__all__ = [
    "EngineFactory",
    "GameOverCoordinator",
    "ResetCallback",
    "ShutdownMode",
]

"""Basic Windows console Lobby Screen for cardy (Issue #31)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import math
import time
from typing import Any

from cardy.networking.client import CardyClient, ClientError
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.table_screen import format_error_notice, format_game_over_notice

InputFn = Callable[[str], str]
OutputFn = Callable[[str], Any]

_START_COMMANDS = frozenset({"start", "start game", "s", "1"})
_REFRESH_COMMANDS = frozenset({"refresh", "r", ""})
_QUIT_COMMANDS = frozenset({"quit", "q", "exit"})


@dataclass(slots=True)
class LobbyScreenResult:
    """Session outcome and transition DTO returned by :func:`run_lobby_screen`."""

    started: bool
    initial_state: dict[str, Any] | None = None
    game_over: dict[str, Any] | None = None
    latest_lobby: dict[str, Any] | None = None
    disconnected: bool = False
    quit_requested: bool = False


def _safe_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def format_lobby_screen(
    lobby_payload: Mapping[str, Any],
    local_player_id: str | None = None,
    is_host: bool = False,
) -> str:
    """Format a ``LOBBY_UPDATE`` payload into a Windows console lobby screen."""
    payload: Mapping[str, Any] = (
        lobby_payload if isinstance(lobby_payload, Mapping) else {}
    )

    raw_phase = payload.get("phase")
    phase = (
        raw_phase.strip()
        if isinstance(raw_phase, str) and raw_phase.strip()
        else "LOBBY"
    )

    raw_host_id = payload.get("host_id")
    host_id = (
        raw_host_id if isinstance(raw_host_id, str) and raw_host_id else None
    )

    raw_players = payload.get("players")
    players_list: list[Mapping[str, Any]] = []
    if isinstance(raw_players, Sequence) and not isinstance(
        raw_players, (str, bytes, bytearray)
    ):
        players_list = [p for p in raw_players if isinstance(p, Mapping)]

    player_count = len(players_list)
    min_players = _safe_non_negative_int(payload.get("min_players"))
    max_players = _safe_non_negative_int(payload.get("max_players"))

    if min_players is not None and max_players is not None:
        count_line = f"Players: {player_count}/{max_players} (min {min_players}, max {max_players})"
    elif max_players is not None:
        count_line = f"Players: {player_count}/{max_players}"
    elif min_players is not None:
        count_line = f"Players: {player_count} (min {min_players})"
    else:
        count_line = f"Players: {player_count}"

    resolved_local_id = (
        local_player_id
        if isinstance(local_player_id, str) and local_player_id
        else None
    )

    player_lines: list[str] = []
    if not players_list:
        player_lines.append("  (no players connected)")
    else:
        for player in players_list:
            raw_pid = player.get("player_id")
            pid = raw_pid if isinstance(raw_pid, str) and raw_pid else "unknown"

            raw_uname = player.get("username")
            uname = (
                raw_uname.strip()
                if isinstance(raw_uname, str) and raw_uname.strip()
                else pid
            )

            player_is_host = bool(player.get("is_host")) or (
                host_id is not None and pid == host_id
            )
            player_is_you = resolved_local_id is not None and pid == resolved_local_id

            badges = ""
            if player_is_host:
                badges += " [HOST]"
            if player_is_you:
                badges += " (you)"

            label = f"{uname} ({pid})" if uname != pid else pid
            player_lines.append(f"  - {label}{badges}")

    if is_host:
        footer_line = (
            "Options: [start / s / 1] Start Game | [refresh / r] Refresh | [quit / q] Quit"
        )
    else:
        footer_line = "Waiting for host to start..."

    lines = [
        "==================== LOBBY ====================",
        f"Phase: {phase} | {count_line}",
        "Connected Players:",
        *player_lines,
        footer_line,
        "===============================================",
    ]
    return "\n".join(lines)


def render_lobby_screen(
    lobby_payload: Mapping[str, Any],
    local_player_id: str | None = None,
    is_host: bool = False,
    output_fn: OutputFn = print,
) -> str:
    """Format and emit the lobby screen via *output_fn*, returning the rendered text."""
    rendered = format_lobby_screen(
        lobby_payload,
        local_player_id=local_player_id,
        is_host=is_host,
    )
    output_fn(rendered)
    return rendered


def _handle_lobby_message(
    msg: WireMessage,
    *,
    client: CardyClient,
    latest_lobby: dict[str, Any] | None,
    output_fn: OutputFn,
) -> tuple[LobbyScreenResult | None, dict[str, Any] | None, bool]:
    """Process one wire message received in the lobby.

    Returns ``(terminal_result, updated_lobby, saw_error)``.
    """
    if msg.type is MessageType.LOBBY_UPDATE:
        return None, dict(msg.payload), False

    if msg.type is MessageType.STATE_UPDATE:
        return (
            LobbyScreenResult(
                started=True,
                initial_state=dict(msg.payload),
                latest_lobby=latest_lobby,
            ),
            None,
            False,
        )

    if msg.type is MessageType.GAME_OVER:
        output_fn(
            format_game_over_notice(
                msg.payload,
                local_player_id=client.player_id,
            )
        )
        return (
            LobbyScreenResult(
                started=False,
                game_over=dict(msg.payload),
                latest_lobby=latest_lobby,
            ),
            None,
            False,
        )

    if msg.type is MessageType.ERROR:
        output_fn(format_error_notice(msg.payload))
        return None, None, True

    return None, None, False


def _drain_lobby_messages(
    client: CardyClient,
    *,
    latest_lobby: dict[str, Any] | None,
    output_fn: OutputFn,
) -> tuple[LobbyScreenResult | None, dict[str, Any] | None]:
    """Drain all currently queued messages without blocking."""
    current_lobby = latest_lobby
    updated_lobby: dict[str, Any] | None = None

    while True:
        msg = client.receive(timeout=0)
        if msg is None:
            if not client.is_connected:
                output_fn("Disconnected from server while in lobby.")
                return (
                    LobbyScreenResult(
                        started=False,
                        disconnected=True,
                        latest_lobby=current_lobby,
                    ),
                    updated_lobby,
                )
            break

        terminal, new_lobby, _ = _handle_lobby_message(
            msg,
            client=client,
            latest_lobby=current_lobby,
            output_fn=output_fn,
        )
        if new_lobby is not None:
            current_lobby = new_lobby
            updated_lobby = new_lobby
        if terminal is not None:
            return terminal, updated_lobby

    return None, updated_lobby


def _wait_after_start_game(
    client: CardyClient,
    *,
    latest_lobby: dict[str, Any] | None,
    output_fn: OutputFn,
    timeout: float,
) -> tuple[LobbyScreenResult | None, dict[str, Any] | None]:
    """Wait briefly for the server response to ``START_GAME``."""
    current_lobby = latest_lobby
    updated_lobby: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break

        msg = client.receive(timeout=remaining)
        if msg is None:
            if not client.is_connected:
                output_fn("Disconnected from server while in lobby.")
                return (
                    LobbyScreenResult(
                        started=False,
                        disconnected=True,
                        latest_lobby=current_lobby,
                    ),
                    updated_lobby,
                )
            break

        terminal, new_lobby, saw_error = _handle_lobby_message(
            msg,
            client=client,
            latest_lobby=current_lobby,
            output_fn=output_fn,
        )
        if new_lobby is not None:
            current_lobby = new_lobby
            updated_lobby = new_lobby
        if terminal is not None:
            return terminal, updated_lobby
        if saw_error:
            return None, updated_lobby

    return None, updated_lobby


def run_lobby_screen(
    client: CardyClient,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
    initial_lobby: Mapping[str, Any] | None = None,
    poll_timeout: float = 0.25,
) -> LobbyScreenResult:
    """Run the interactive Windows console Lobby Screen for *client*.

    - When ``client.is_host`` is ``True``, displays connected players and offers
      host-only ``Start Game`` / ``refresh`` / ``quit`` console commands.
    - When ``client.is_host`` is ``False``, never offers ``Start Game`` and never
      sends ``START_GAME``; waits cleanly for ``LOBBY_UPDATE``, ``STATE_UPDATE``,
      ``GAME_OVER``, or disconnect.
    """
    if client is None:
        raise ValueError("client must not be None.")
    if (
        isinstance(poll_timeout, bool)
        or not isinstance(poll_timeout, (int, float))
        or not math.isfinite(poll_timeout)
        or poll_timeout <= 0.0
    ):
        raise ValueError(
            f"poll_timeout must be a positive finite number, got {poll_timeout!r}."
        )
    resolved_timeout = float(poll_timeout)

    latest_lobby: dict[str, Any] | None = (
        dict(initial_lobby) if isinstance(initial_lobby, Mapping) else None
    )

    try:
        terminal, updated_lobby = _drain_lobby_messages(
            client,
            latest_lobby=latest_lobby,
            output_fn=output_fn,
        )
        if updated_lobby is not None:
            latest_lobby = updated_lobby
        if terminal is not None:
            return terminal

        if latest_lobby is None:
            msg = client.receive(timeout=resolved_timeout)
            if msg is None:
                if not client.is_connected:
                    output_fn("Disconnected from server while in lobby.")
                    return LobbyScreenResult(
                        started=False,
                        disconnected=True,
                        latest_lobby=latest_lobby,
                    )
            else:
                terminal, new_lobby, _ = _handle_lobby_message(
                    msg,
                    client=client,
                    latest_lobby=latest_lobby,
                    output_fn=output_fn,
                )
                if new_lobby is not None:
                    latest_lobby = new_lobby
                if terminal is not None:
                    return terminal

                terminal, updated_lobby = _drain_lobby_messages(
                    client,
                    latest_lobby=latest_lobby,
                    output_fn=output_fn,
                )
                if updated_lobby is not None:
                    latest_lobby = updated_lobby
                if terminal is not None:
                    return terminal

        is_host = bool(client.is_host)
        if latest_lobby is not None:
            render_lobby_screen(
                latest_lobby,
                local_player_id=client.player_id,
                is_host=is_host,
                output_fn=output_fn,
            )
        elif is_host:
            render_lobby_screen(
                {"phase": "LOBBY", "players": []},
                local_player_id=client.player_id,
                is_host=True,
                output_fn=output_fn,
            )

        if not is_host:
            while True:
                msg = client.receive(timeout=resolved_timeout)
                if msg is None:
                    if not client.is_connected:
                        output_fn("Disconnected from server while in lobby.")
                        return LobbyScreenResult(
                            started=False,
                            disconnected=True,
                            latest_lobby=latest_lobby,
                        )
                    continue

                terminal, new_lobby, _ = _handle_lobby_message(
                    msg,
                    client=client,
                    latest_lobby=latest_lobby,
                    output_fn=output_fn,
                )
                if new_lobby is not None:
                    latest_lobby = new_lobby
                    render_lobby_screen(
                        latest_lobby,
                        local_player_id=client.player_id,
                        is_host=False,
                        output_fn=output_fn,
                    )
                if terminal is not None:
                    return terminal

        while True:
            terminal, updated_lobby = _drain_lobby_messages(
                client,
                latest_lobby=latest_lobby,
                output_fn=output_fn,
            )
            if updated_lobby is not None:
                latest_lobby = updated_lobby
                render_lobby_screen(
                    latest_lobby,
                    local_player_id=client.player_id,
                    is_host=True,
                    output_fn=output_fn,
                )
            if terminal is not None:
                return terminal

            raw_cmd = input_fn("Lobby command (start/refresh/quit): ")
            cmd = raw_cmd.strip().lower()

            terminal, updated_lobby = _drain_lobby_messages(
                client,
                latest_lobby=latest_lobby,
                output_fn=output_fn,
            )
            if updated_lobby is not None:
                latest_lobby = updated_lobby
            if terminal is not None:
                return terminal

            if cmd in _QUIT_COMMANDS:
                output_fn("Leaving lobby.")
                return LobbyScreenResult(
                    started=False,
                    quit_requested=True,
                    latest_lobby=latest_lobby,
                )

            if cmd in _REFRESH_COMMANDS:
                render_lobby_screen(
                    latest_lobby
                    if latest_lobby is not None
                    else {"phase": "LOBBY", "players": []},
                    local_player_id=client.player_id,
                    is_host=True,
                    output_fn=output_fn,
                )
                continue

            if cmd in _START_COMMANDS:
                if updated_lobby is not None:
                    render_lobby_screen(
                        updated_lobby,
                        local_player_id=client.player_id,
                        is_host=True,
                        output_fn=output_fn,
                    )
                try:
                    client.send_start_game()
                except ClientError as exc:
                    output_fn(f"Connection closed while starting game: {exc}")
                    return LobbyScreenResult(
                        started=False,
                        disconnected=True,
                        latest_lobby=latest_lobby,
                    )

                terminal, post_start_lobby = _wait_after_start_game(
                    client,
                    latest_lobby=latest_lobby,
                    output_fn=output_fn,
                    timeout=max(resolved_timeout, 0.5),
                )
                if post_start_lobby is not None:
                    latest_lobby = post_start_lobby
                    if terminal is None:
                        render_lobby_screen(
                            latest_lobby,
                            local_player_id=client.player_id,
                            is_host=True,
                            output_fn=output_fn,
                        )
                if terminal is not None:
                    return terminal
                continue

            if updated_lobby is not None:
                render_lobby_screen(
                    updated_lobby,
                    local_player_id=client.player_id,
                    is_host=True,
                    output_fn=output_fn,
                )
            output_fn(
                f"Invalid command {raw_cmd.strip()!r}. "
                "Enter 'start' to start the game, 'refresh' to refresh, or 'quit' to leave."
            )
    except (EOFError, KeyboardInterrupt):
        output_fn("\nLeaving lobby.")
        return LobbyScreenResult(
            started=False,
            quit_requested=True,
            latest_lobby=latest_lobby,
        )


__all__ = [
    "InputFn",
    "LobbyScreenResult",
    "OutputFn",
    "format_lobby_screen",
    "render_lobby_screen",
    "run_lobby_screen",
]

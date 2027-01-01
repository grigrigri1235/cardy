"""Thread-safe state and lobby broadcast coordinator for cardy (Issue #23)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from cardy.contracts.engine import EngineResult, GameStateProtocol
from cardy.networking.lobby import LobbyManager
from cardy.networking.serializer import (
    serialize_game_over,
    serialize_state_per_player,
)
from cardy.networking.server import CardyServer, ClientConnection
from cardy.protocol.messages import MessageType

if TYPE_CHECKING:
    from cardy.networking.router import ErrorNotifier, GameSessionRouter

logger = logging.getLogger(__name__)


class StateBroadcaster:
    """Broadcasts lobby updates, player-scoped game states, and game-over events.

    Coordinates with ``CardyServer`` and ``LobbyManager`` to push:
    - ``LOBBY_UPDATE`` to all joined connections via ``broadcast_lobby()``.
    - Individualized ``STATE_UPDATE`` payloads per connected player via
      ``broadcast_state()`` so each player sees only their own hand and
      opponents' card counts.
    - The last ``STATE_UPDATE`` and then ``GAME_OVER`` to all joined
      connections via ``broadcast_game_over()``.
    """

    def __init__(
        self,
        server: CardyServer,
        lobby: LobbyManager,
        error_responder: ErrorNotifier | None = None,
    ) -> None:
        if server is None:
            raise ValueError("server must not be None.")
        if lobby is None:
            raise ValueError("lobby must not be None.")
        if error_responder is not None and not callable(error_responder):
            raise TypeError("error_responder must be callable or None.")

        self._server = server
        self._lobby = lobby
        self._error_responder: ErrorNotifier | None = error_responder
        self._lock = threading.RLock()

    @property
    def server(self) -> CardyServer:
        """Return the bound ``CardyServer`` instance."""
        return self._server

    @property
    def lobby(self) -> LobbyManager:
        """Return the bound ``LobbyManager`` instance."""
        return self._lobby

    @property
    def error_responder(self) -> ErrorNotifier | None:
        """Return the configured optional error responder callback."""
        with self._lock:
            return self._error_responder

    def set_error_responder(self, error_responder: ErrorNotifier | None) -> None:
        """Set or clear the optional error responder callback."""
        if error_responder is not None and not callable(error_responder):
            raise TypeError("error_responder must be callable or None.")
        with self._lock:
            self._error_responder = error_responder

    def broadcast_lobby(self) -> int:
        """Push the current ``LOBBY_UPDATE`` payload to all joined clients."""
        with self._lock:
            payload = self._lobby.to_lobby_payload()
            return self._server.broadcast_raw(
                MessageType.LOBBY_UPDATE,
                payload,
                joined_only=True,
            )

    def broadcast_state(self, state: GameStateProtocol) -> int:
        """Push individualized ``STATE_UPDATE`` payloads to all connected players.

        Unjoined connections, closed connections, and connections whose
        ``player_id`` is absent from *state* are skipped safely without
        interrupting delivery to remaining players.
        """
        if state is None:
            raise ValueError("state must not be None.")

        with self._lock:
            payloads = serialize_state_per_player(state)

            def _build_payload(
                conn: ClientConnection,
            ) -> tuple[MessageType, Mapping[str, Any]] | None:
                if not conn.joined or conn.player_id is None or conn.closed:
                    return None
                player_payload = payloads.get(conn.player_id)
                if player_payload is None:
                    logger.debug(
                        "Skipping STATE_UPDATE for connection %s (player_id=%r not in state).",
                        conn.conn_id,
                        conn.player_id,
                    )
                    return None
                return (MessageType.STATE_UPDATE, player_payload)

            return self._server.broadcast_per_connection(
                _build_payload,
                joined_only=True,
            )

    def broadcast_game_over(
        self,
        result: EngineResult,
        state: GameStateProtocol | None = None,
    ) -> int:
        """Send each player the last state, then ``GAME_OVER`` to all joined clients.

        The state is *state*, or ``result.state`` without one. The return value
        counts the ``GAME_OVER`` deliveries.
        """
        if result is None:
            raise ValueError("result must not be None.")

        with self._lock:
            last_state = state if state is not None else result.state
            if last_state is not None:
                self.broadcast_state(last_state)
            payload = serialize_game_over(result, state)
            if payload.get("winner_username") is None and payload.get("winner_id") is not None:
                lobby_player = self._lobby.get_player(payload["winner_id"])
                if lobby_player is not None:
                    payload["winner_username"] = lobby_player.username

            return self._server.broadcast_raw(
                MessageType.GAME_OVER,
                payload,
                joined_only=True,
            )

    def _notify_state(self, state: GameStateProtocol) -> None:
        self.broadcast_state(state)

    def _notify_game_over(self, result: EngineResult) -> None:
        self.broadcast_game_over(result)

    def attach_to_router(
        self,
        router: GameSessionRouter,
        *,
        error_responder: ErrorNotifier | None = None,
    ) -> None:
        """Attach state and game-over broadcast hooks to *router*.

        If *error_responder* (or ``self.error_responder``) is configured,
        also registers it as *router*'s ``error_notifier``.
        """
        if router is None:
            raise ValueError("router must not be None.")
        if error_responder is not None and not callable(error_responder):
            raise TypeError("error_responder must be callable or None.")

        router.set_state_notifier(self._notify_state)
        router.set_game_over_notifier(self._notify_game_over)
        resolved_error = error_responder if error_responder is not None else self.error_responder
        if resolved_error is not None:
            router.set_error_notifier(resolved_error)


__all__ = ["StateBroadcaster"]

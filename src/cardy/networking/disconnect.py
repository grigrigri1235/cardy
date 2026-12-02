"""Disconnect cleanup coordinator for lobby and active-game sessions (Issue #27)."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from cardy.contracts.engine import (
    EngineResult,
    GameEngineProtocol,
    GamePhase,
)
from cardy.contracts.errors import EngineError, PlayerNotFoundError
from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.lobby import LobbyManager
from cardy.networking.server import CardyServer, ClientConnection

if TYPE_CHECKING:
    from cardy.networking.router import GameOverNotifier, GameSessionRouter

logger = logging.getLogger(__name__)


class DisconnectCoordinator:
    """Thread-safe coordinator removing disconnected players and broadcasting updates.

    Handles client disconnects across all session phases:
    - ``GamePhase.LOBBY``: removes the player from ``LobbyManager``, syncs any
      automatic host promotion onto ``CardyServer``, and broadcasts
      ``LOBBY_UPDATE`` via ``StateBroadcaster``.
    - ``GamePhase.PLAYING``: ignores unjoined connections, removes the player
      from ``LobbyManager``, calls ``engine.remove_player(player_id)``
      (resilient to ``PlayerNotFoundError`` / ``EngineError``), and either
      transitions to ``GamePhase.FINISHED`` and invokes ``game_over_handler``
      (or ``broadcaster.broadcast_game_over``) when the game ends, or
      broadcasts individualized ``STATE_UPDATE`` payloads to remaining players.
    - ``GamePhase.FINISHED``: cleans up lobby tracking safely without calling
      ``engine.remove_player`` or re-triggering ``GAME_OVER``.
    """

    def __init__(
        self,
        server: CardyServer,
        lobby: LobbyManager,
        engine: GameEngineProtocol,
        broadcaster: StateBroadcaster,
        game_over_handler: GameOverNotifier | None = None,
    ) -> None:
        if server is None:
            raise ValueError("server must not be None.")
        if lobby is None:
            raise ValueError("lobby must not be None.")
        if engine is None:
            raise ValueError("engine must not be None.")
        if broadcaster is None:
            raise ValueError("broadcaster must not be None.")
        if game_over_handler is not None and not callable(game_over_handler):
            raise TypeError("game_over_handler must be callable or None.")

        self._server = server
        self._lobby = lobby
        self._engine = engine
        self._broadcaster = broadcaster
        self._game_over_handler: GameOverNotifier | None = game_over_handler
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
    def engine(self) -> GameEngineProtocol:
        """Return the bound ``GameEngineProtocol`` instance."""
        with self._lock:
            return self._engine

    @property
    def broadcaster(self) -> StateBroadcaster:
        """Return the bound ``StateBroadcaster`` instance."""
        return self._broadcaster

    @property
    def game_over_handler(self) -> GameOverNotifier | None:
        """Return the optional callback invoked when a disconnect ends the game."""
        with self._lock:
            return self._game_over_handler

    def set_game_over_handler(self, handler: GameOverNotifier | None) -> None:
        """Set or clear the callback invoked when a disconnect causes ``GAME_OVER``."""
        if handler is not None and not callable(handler):
            raise TypeError("game_over_handler must be callable or None.")
        with self._lock:
            self._game_over_handler = handler

    def set_engine(self, engine: GameEngineProtocol) -> None:
        """Replace the active ``GameEngineProtocol`` (e.g., on session reset)."""
        if engine is None:
            raise ValueError("engine must not be None.")
        with self._lock:
            self._engine = engine

    def attach_to_router(
        self,
        router: GameSessionRouter,
        *,
        game_over_handler: GameOverNotifier | None = None,
    ) -> None:
        """Attach ``handle_disconnect`` as *router*'s disconnect handler."""
        if router is None:
            raise ValueError("router must not be None.")
        if game_over_handler is not None:
            self.set_game_over_handler(game_over_handler)
        router.set_disconnect_handler(self.handle_disconnect)

    def handle_disconnect(self, conn: ClientConnection) -> None:
        """Remove a disconnected connection from the lobby or active game."""
        game_over_result, handler_to_call = self._process_disconnect(conn)
        self._dispatch_game_over(game_over_result, handler_to_call)

    def _process_disconnect(
        self, conn: ClientConnection
    ) -> tuple[EngineResult | None, GameOverNotifier | None]:
        """Run locked disconnect cleanup and return pending ``GAME_OVER`` dispatch info."""
        if conn is None:
            return None, None

        with self._lock:
            phase = self._lobby.phase
            if phase == GamePhase.LOBBY:
                removed = self._lobby.remove_by_conn(conn.conn_id)
                if removed is None:
                    return None, None
                self._sync_lobby_host_and_broadcast_locked()
                return None, None

            if phase == GamePhase.FINISHED:
                self._lobby.remove_by_conn(conn.conn_id)
                return None, None

            if phase != GamePhase.PLAYING:
                return None, None

            if not conn.joined or conn.player_id is None:
                return None, None

            self._lobby.remove_by_conn(conn.conn_id)
            result = self._remove_from_engine_locked(conn.player_id)
            if result is None:
                return None, None

            if result.game_over or result.state.phase == GamePhase.FINISHED:
                self._lobby.set_phase(GamePhase.FINISHED)
                return result, self._game_over_handler

            self._broadcaster.broadcast_state(result.state)
            return None, None

    def remove_player(self, player_id: str) -> EngineResult | None:
        """Remove *player_id* from the lobby or active engine and broadcast state."""
        if not isinstance(player_id, str) or not player_id.strip():
            return None

        game_over_result: EngineResult | None = None
        handler_to_call: GameOverNotifier | None = None

        with self._lock:
            phase = self._lobby.phase
            if phase == GamePhase.LOBBY:
                removed = self._lobby.remove_player(player_id)
                if removed is None:
                    return None
                self._sync_lobby_host_and_broadcast_locked()
                return None

            if phase == GamePhase.FINISHED:
                self._lobby.remove_player(player_id)
                return None

            if phase != GamePhase.PLAYING:
                return None

            self._lobby.remove_player(player_id)
            result = self._remove_from_engine_locked(player_id)
            if result is None:
                return None

            if result.game_over or result.state.phase == GamePhase.FINISHED:
                self._lobby.set_phase(GamePhase.FINISHED)
                game_over_result = result
                handler_to_call = self._game_over_handler
            else:
                self._broadcaster.broadcast_state(result.state)
                return result

        self._dispatch_game_over(game_over_result, handler_to_call)
        return game_over_result

    def _sync_lobby_host_and_broadcast_locked(self) -> None:
        new_host_id = self._lobby.host_id
        if new_host_id is not None:
            new_host = self._lobby.get_player(new_host_id)
            if new_host is not None:
                self._server.assign_player_identity(
                    new_host.conn_id,
                    new_host.player_id,
                    new_host.username,
                    is_host=True,
                )
        self._broadcaster.broadcast_lobby()

    def _remove_from_engine_locked(self, player_id: str) -> EngineResult | None:
        try:
            return self._engine.remove_player(player_id)
        except PlayerNotFoundError:
            logger.debug(
                "Player %r not found in engine during disconnect cleanup; ignoring.",
                player_id,
            )
            return None
        except EngineError as exc:
            logger.warning(
                "EngineError removing disconnected player %r (%s): %s",
                player_id,
                exc.code,
                exc,
            )
            return None

    def _dispatch_game_over(
        self,
        result: EngineResult | None,
        handler: GameOverNotifier | None,
    ) -> None:
        if result is None:
            return
        if handler is not None:
            handler(result)
        else:
            self._broadcaster.broadcast_game_over(result, result.state)


__all__ = ["DisconnectCoordinator"]

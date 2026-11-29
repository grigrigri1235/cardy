"""Server session command router integrating CardyServer, LobbyManager, and GameEngineProtocol (Issue #20)."""

from __future__ import annotations

import threading
from collections.abc import Callable

from cardy.contracts.engine import (
    EngineResult,
    GameEngineProtocol,
    GamePhase,
    GameStateProtocol,
    PlayCardAction,
)
from cardy.contracts.errors import EngineError, InvalidActionError
from cardy.networking.lobby import LobbyManager
from cardy.networking.server import CardyServer, ClientConnection, DisconnectHandler
from cardy.protocol.messages import MessageType, WireMessage

StateNotifier = Callable[[GameStateProtocol], None]
ErrorNotifier = Callable[[ClientConnection, str, str], None]
GameOverNotifier = Callable[[EngineResult], None]


class GameSessionRouter:
    """Thread-safe router wiring ``CardyServer`` messages to ``LobbyManager`` and ``GameEngineProtocol``."""

    def __init__(
        self,
        server: CardyServer,
        engine: GameEngineProtocol,
        lobby: LobbyManager,
        *,
        state_notifier: StateNotifier | None = None,
        error_notifier: ErrorNotifier | None = None,
        game_over_notifier: GameOverNotifier | None = None,
        disconnect_handler: DisconnectHandler | None = None,
        auto_attach: bool = True,
    ) -> None:
        self._server = server
        self._engine = engine
        self._lobby = lobby
        self._lock = threading.RLock()

        self._state_notifier = state_notifier
        self._error_notifier = error_notifier
        self._game_over_notifier = game_over_notifier
        self._disconnect_handler = disconnect_handler
        self._attached = False

        if auto_attach:
            self.attach()

    @property
    def server(self) -> CardyServer:
        """Return the bound ``CardyServer`` instance."""
        return self._server

    @property
    def engine(self) -> GameEngineProtocol:
        """Return the bound ``GameEngineProtocol`` instance."""
        return self._engine

    @property
    def lobby(self) -> LobbyManager:
        """Return the bound ``LobbyManager`` instance."""
        return self._lobby

    @property
    def is_attached(self) -> bool:
        """Return ``True`` if handlers are currently registered on ``server``."""
        with self._lock:
            return self._attached

    def set_state_notifier(self, notifier: StateNotifier | None) -> None:
        """Set or clear the callback invoked when game state updates."""
        with self._lock:
            self._state_notifier = notifier

    def set_error_notifier(self, notifier: ErrorNotifier | None) -> None:
        """Set or clear the callback invoked to deliver errors to a client."""
        with self._lock:
            self._error_notifier = notifier

    def set_game_over_notifier(self, notifier: GameOverNotifier | None) -> None:
        """Set or clear the callback invoked when a game reaches ``GAME_OVER``."""
        with self._lock:
            self._game_over_notifier = notifier

    def set_disconnect_handler(self, handler: DisconnectHandler | None) -> None:
        """Set or clear the post-lobby disconnect hook (for M3 engine removal)."""
        with self._lock:
            self._disconnect_handler = handler

    def attach(self) -> None:
        """Register protocol message and disconnect handlers on ``CardyServer``."""
        with self._lock:
            self._server.register_handler(MessageType.JOIN, self._handle_join)
            self._server.register_handler(MessageType.START_GAME, self._handle_start_game)
            self._server.register_handler(MessageType.PLAY_CARD, self._handle_play_card)
            self._server.register_handler(MessageType.LEAVE, self._handle_leave)
            self._server.set_on_disconnect(self.handle_disconnect)
            self._attached = True

    def detach(self) -> None:
        """Unregister protocol message handlers from ``CardyServer``."""
        with self._lock:
            self._server.unregister_handler(MessageType.JOIN)
            self._server.unregister_handler(MessageType.START_GAME)
            self._server.unregister_handler(MessageType.PLAY_CARD)
            self._server.unregister_handler(MessageType.LEAVE)
            self._server.set_on_disconnect(None)
            self._attached = False

    def _handle_join(self, conn: ClientConnection, wire_msg: WireMessage) -> None:
        raw_username = wire_msg.payload.get("username")
        raw_token = wire_msg.payload.get("host_token")

        try:
            with self._lock:
                player = self._lobby.register_player(
                    conn.conn_id,
                    raw_username,  # type: ignore[arg-type]
                    host_token=raw_token,  # type: ignore[arg-type]
                )
                assigned = self._server.assign_player_identity(
                    conn.conn_id,
                    player.player_id,
                    player.username,
                    is_host=player.is_host,
                )
                if assigned is None:
                    self._lobby.remove_by_conn(conn.conn_id)
                    return

                self._server.send_to_connection(
                    conn.conn_id,
                    MessageType.WELCOME,
                    {
                        "player_id": player.player_id,
                        "username": player.username,
                        "is_host": player.is_host,
                    },
                )
                self._server.broadcast_raw(
                    MessageType.LOBBY_UPDATE,
                    self._lobby.to_lobby_payload(),
                    joined_only=True,
                )
        except EngineError as exc:
            self._notify_error(conn, exc.code, str(exc))

    def _handle_start_game(self, conn: ClientConnection, _wire_msg: WireMessage) -> None:
        if not conn.joined or conn.player_id is None:
            self._notify_error(
                conn,
                "HANDSHAKE_REQUIRED",
                "First message must be JOIN before starting the game.",
            )
            return

        try:
            with self._lock:
                players = self._lobby.validate_start_game(conn.player_id)
                state = self._engine.start_game(players)
                self._lobby.mark_started()
                self._notify_state(state)
        except EngineError as exc:
            self._notify_error(conn, exc.code, str(exc))

    def _handle_play_card(self, conn: ClientConnection, wire_msg: WireMessage) -> None:
        if not conn.joined or conn.player_id is None:
            self._notify_error(
                conn,
                "HANDSHAKE_REQUIRED",
                "First message must be JOIN before playing a card.",
            )
            return

        raw_card_id = wire_msg.payload.get("card_id")
        if not isinstance(raw_card_id, str) or not raw_card_id.strip():
            self._notify_error(
                conn,
                "INVALID_ACTION",
                "PLAY_CARD payload field 'card_id' must be a non-empty string.",
            )
            return

        # Never trust any client-supplied player_id; bind to authenticated connection identity.
        action = PlayCardAction(player_id=conn.player_id, card_id=raw_card_id)

        try:
            with self._lock:
                if self._lobby.phase != GamePhase.PLAYING:
                    raise InvalidActionError(
                        f"Cannot play card while game is in phase {self._lobby.phase.value}."
                    )

                result = self._engine.handle_action(action)
                if result.game_over:
                    self._lobby.set_phase(GamePhase.FINISHED)
                    self._notify_game_over(result)
                else:
                    self._notify_state(result.state)
        except EngineError as exc:
            self._notify_error(conn, exc.code, str(exc))

    def _handle_leave(self, conn: ClientConnection, _wire_msg: WireMessage) -> None:
        # Delegate through server.disconnect_connection so socket cleanup and
        # handle_disconnect run atomically and exactly once.
        self._server.disconnect_connection(conn.conn_id, notify=True)

    def handle_disconnect(self, conn: ClientConnection) -> None:
        """Coordinate lobby or active-game cleanup when a client disconnects."""
        with self._lock:
            if self._lobby.phase == GamePhase.LOBBY:
                removed = self._lobby.remove_by_conn(conn.conn_id)
                if removed is None:
                    return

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

                self._server.broadcast_raw(
                    MessageType.LOBBY_UPDATE,
                    self._lobby.to_lobby_payload(),
                    joined_only=True,
                )
                return

            if not conn.joined or conn.player_id is None:
                return

            disconnect_handler = self._disconnect_handler

        if disconnect_handler is not None:
            disconnect_handler(conn)

    def _notify_state(self, state: GameStateProtocol) -> None:
        notifier = self._state_notifier
        if notifier is not None:
            notifier(state)
            return

        # Fallback summary broadcast when M2 per-player serializer is not attached yet.
        self._server.broadcast_raw(
            MessageType.STATE_UPDATE,
            {
                "phase": state.phase.value,
                "active_player_id": state.active_player_id,
                "winner_id": state.winner_id,
            },
            joined_only=True,
        )

    def _notify_game_over(self, result: EngineResult) -> None:
        notifier = self._game_over_notifier
        if notifier is not None:
            notifier(result)
            return

        self._server.broadcast_raw(
            MessageType.GAME_OVER,
            {
                "phase": result.state.phase.value,
                "reason": result.reason,
                "winner_id": result.winner_id,
                "winner_username": self._resolve_winner_username(result),
            },
            joined_only=True,
        )

    def _notify_error(self, conn: ClientConnection, code: str, message: str) -> None:
        notifier = self._error_notifier
        if notifier is not None:
            notifier(conn, code, message)
            return
        self._server.send_error(conn.conn_id, code=code, message=message)

    def _resolve_winner_username(self, result: EngineResult) -> str | None:
        if result.winner_id is None:
            return None
        for player in result.state.players:
            if player.player_id == result.winner_id:
                return player.username
        lobby_player = self._lobby.get_player(result.winner_id)
        return lobby_player.username if lobby_player is not None else None


__all__ = [
    "ErrorNotifier",
    "GameOverNotifier",
    "GameSessionRouter",
    "StateNotifier",
]

"""Server session command router integrating CardyServer, LobbyManager, and GameEngineProtocol (Issue #20)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

from cardy.contracts.engine import (
    ACTION_PASS,
    ACTION_PLAY,
    EngineResult,
    GameAction,
    GameEngineProtocol,
    GamePhase,
    GameStateProtocol,
    PlayCardAction,
)
from cardy.contracts.errors import EngineError, InvalidActionError
from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.disconnect import DisconnectCoordinator
from cardy.networking.errors import ErrorResponder
from cardy.networking.lobby import LobbyManager
from cardy.networking.server import CardyServer, ClientConnection, DisconnectHandler
from cardy.networking.shutdown import GameOverCoordinator, ShutdownMode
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
        broadcaster: StateBroadcaster | None = None,
        error_responder: ErrorResponder | None = None,
        disconnect_coordinator: DisconnectCoordinator | None = None,
        game_over_coordinator: GameOverCoordinator | None = None,
        shutdown_mode: ShutdownMode | str = ShutdownMode.KEEP_OPEN,
        auto_attach: bool = True,
    ) -> None:
        self._server = server
        self._engine = engine
        self._lobby = lobby
        self._lock = threading.RLock()

        if broadcaster is not None:
            self._broadcaster = broadcaster
        elif game_over_coordinator is not None:
            self._broadcaster = game_over_coordinator.broadcaster
        elif disconnect_coordinator is not None:
            self._broadcaster = disconnect_coordinator.broadcaster
        else:
            self._broadcaster = StateBroadcaster(server, lobby)

        self._error_responder = (
            error_responder if error_responder is not None else ErrorResponder(server)
        )

        self._state_notifier = state_notifier
        self._error_notifier = error_notifier
        self._game_over_notifier: GameOverNotifier | None = None
        self._game_over_coordinator: GameOverCoordinator | None = None
        self._disconnect_coordinator: DisconnectCoordinator | None = None
        self._owns_disconnect_coordinator = False
        self._disconnect_handler: DisconnectHandler | None = None
        self._attached = False

        if game_over_coordinator is not None:
            self._game_over_coordinator = game_over_coordinator
            game_over_coordinator.attach_to_router(self)
            if game_over_notifier is not None:
                self._game_over_notifier = game_over_notifier
        elif game_over_notifier is not None:
            self._game_over_notifier = game_over_notifier
        else:
            self._game_over_coordinator = GameOverCoordinator(
                server,
                lobby,
                self._broadcaster,
                mode=shutdown_mode,
            )
            self._game_over_coordinator.attach_to_router(self)

        if disconnect_coordinator is not None:
            self._disconnect_coordinator = disconnect_coordinator
            if disconnect_handler is None:
                if (
                    disconnect_coordinator.game_over_handler is None
                    and self._game_over_notifier is not None
                ):
                    disconnect_coordinator.set_game_over_handler(self._game_over_notifier)
                self._disconnect_handler = disconnect_coordinator.handle_disconnect
            else:
                self._disconnect_handler = disconnect_handler
        elif disconnect_handler is not None:
            self._disconnect_handler = disconnect_handler
        else:
            self._disconnect_coordinator = DisconnectCoordinator(
                server,
                lobby,
                engine,
                self._broadcaster,
                game_over_handler=self._game_over_notifier,
            )
            self._owns_disconnect_coordinator = True
            self._disconnect_handler = self._disconnect_coordinator.handle_disconnect

        if auto_attach:
            self.attach()

    @property
    def server(self) -> CardyServer:
        """Return the bound ``CardyServer`` instance."""
        return self._server

    @property
    def engine(self) -> GameEngineProtocol:
        """Return the bound ``GameEngineProtocol`` instance."""
        with self._lock:
            return self._engine

    @property
    def lobby(self) -> LobbyManager:
        """Return the bound ``LobbyManager`` instance."""
        return self._lobby

    @property
    def broadcaster(self) -> StateBroadcaster:
        """Return the ``StateBroadcaster`` used for default lobby/state/game-over broadcasts."""
        return self._broadcaster

    @property
    def error_responder(self) -> ErrorResponder:
        """Return the ``ErrorResponder`` used for default sanitized unicast error responses."""
        return self._error_responder

    @property
    def disconnect_coordinator(self) -> DisconnectCoordinator | None:
        """Return the wired ``DisconnectCoordinator``, if any."""
        with self._lock:
            return self._disconnect_coordinator

    @property
    def game_over_coordinator(self) -> GameOverCoordinator | None:
        """Return the wired ``GameOverCoordinator``, if any."""
        with self._lock:
            return self._game_over_coordinator

    @property
    def is_attached(self) -> bool:
        """Return ``True`` if handlers are currently registered on ``server``."""
        with self._lock:
            return self._attached

    def set_engine(self, engine: GameEngineProtocol) -> None:
        """Replace the active ``GameEngineProtocol`` (e.g., on session reset)."""
        if engine is None:
            raise ValueError("engine must not be None.")
        with self._lock:
            self._engine = engine
            if (
                self._disconnect_coordinator is not None
                and self._disconnect_handler == self._disconnect_coordinator.handle_disconnect
            ):
                self._disconnect_coordinator.set_engine(engine)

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
            if (
                self._owns_disconnect_coordinator
                and self._disconnect_coordinator is not None
            ):
                self._disconnect_coordinator.set_game_over_handler(notifier)

    def set_disconnect_handler(self, handler: DisconnectHandler | None) -> None:
        """Set or clear the post-lobby disconnect hook (for M3 engine removal)."""
        with self._lock:
            self._disconnect_handler = handler
            if (
                self._disconnect_coordinator is not None
                and handler != self._disconnect_coordinator.handle_disconnect
            ):
                self._owns_disconnect_coordinator = False

    def attach(self) -> None:
        """Register protocol message and disconnect handlers on ``CardyServer``."""
        with self._lock:
            self._server.register_handler(MessageType.JOIN, self._handle_join)
            self._server.register_handler(MessageType.START_GAME, self._handle_start_game)
            self._server.register_handler(MessageType.PLAY_CARD, self._handle_play_card)
            self._server.register_handler(MessageType.ACTION, self._handle_action)
            self._server.register_handler(MessageType.LEAVE, self._handle_leave)
            self._server.set_on_disconnect(self.handle_disconnect)
            self._attached = True

    def detach(self) -> None:
        """Unregister protocol message handlers from ``CardyServer``."""
        with self._lock:
            self._server.unregister_handler(MessageType.JOIN)
            self._server.unregister_handler(MessageType.START_GAME)
            self._server.unregister_handler(MessageType.PLAY_CARD)
            self._server.unregister_handler(MessageType.ACTION)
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
                self._broadcaster.broadcast_lobby()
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
        self._dispatch_action(conn, action, "play card")

    def _handle_action(self, conn: ClientConnection, wire_msg: WireMessage) -> None:
        if not conn.joined or conn.player_id is None:
            self._notify_error(
                conn,
                "HANDSHAKE_REQUIRED",
                "First message must be JOIN before sending an action.",
            )
            return

        payload = wire_msg.payload
        action_type = payload.get("action_type")
        if action_type not in (ACTION_PLAY, ACTION_PASS):
            self._notify_error(
                conn,
                "INVALID_ACTION",
                "ACTION payload field 'action_type' must be 'play' or 'pass'.",
            )
            return

        raw_inner = payload.get("payload", {})
        if raw_inner is None:
            raw_inner = {}
        if not isinstance(raw_inner, Mapping):
            self._notify_error(
                conn,
                "INVALID_ACTION",
                "ACTION payload field 'payload' must be an object.",
            )
            return

        inner: dict[str, Any] = {}
        if action_type == ACTION_PLAY:
            card_ids = raw_inner.get("card_ids")
            if (
                not isinstance(card_ids, list)
                or not card_ids
                or any(not isinstance(c, str) or not c.strip() for c in card_ids)
                or len(set(card_ids)) != len(card_ids)
            ):
                self._notify_error(
                    conn,
                    "INVALID_ACTION",
                    "ACTION play requires 'card_ids': a non-empty list of unique, "
                    "non-empty strings.",
                )
                return
            inner = {"card_ids": list(card_ids)}

        # Never trust any client-supplied player_id; bind to authenticated connection identity.
        action = GameAction(player_id=conn.player_id, action_type=action_type, payload=inner)
        self._dispatch_action(conn, action, "act")

    def _dispatch_action(
        self, conn: ClientConnection, action: PlayCardAction | GameAction, verb: str
    ) -> None:
        """Check the phase, run *action* on the engine and fan out state or game over."""
        game_over_result: EngineResult | None = None
        try:
            with self._lock:
                if self._lobby.phase != GamePhase.PLAYING:
                    raise InvalidActionError(
                        f"Cannot {verb} while game is in phase {self._lobby.phase.value}."
                    )

                result = self._engine.handle_action(action)
                if result.game_over or result.state.phase == GamePhase.FINISHED:
                    self._lobby.set_phase(GamePhase.FINISHED)
                    game_over_result = result
                else:
                    self._notify_state(result.state)
        except EngineError as exc:
            self._notify_error(conn, exc.code, str(exc))
            return

        if game_over_result is not None:
            self._notify_game_over(game_over_result)

    def _handle_leave(self, conn: ClientConnection, _wire_msg: WireMessage) -> None:
        # Delegate through server.disconnect_connection so socket cleanup and
        # handle_disconnect run atomically and exactly once.
        self._server.disconnect_connection(conn.conn_id, notify=True)

    def handle_disconnect(self, conn: ClientConnection) -> None:
        """Coordinate lobby or active-game cleanup when a client disconnects."""
        game_over_result: EngineResult | None = None
        game_over_handler: GameOverNotifier | None = None
        bound_coordinator: DisconnectCoordinator | None = None
        custom_handler: DisconnectHandler | None = None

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

                self._broadcaster.broadcast_lobby()
                return

            if not conn.joined or conn.player_id is None:
                return

            disconnect_handler = self._disconnect_handler
            if disconnect_handler is None:
                return

            if (
                isinstance(getattr(disconnect_handler, "__self__", None), DisconnectCoordinator)
                and getattr(disconnect_handler, "__func__", None)
                is DisconnectCoordinator.handle_disconnect
            ):
                bound_coordinator = disconnect_handler.__self__  # type: ignore[assignment]
                game_over_result, game_over_handler = bound_coordinator._process_disconnect(
                    conn
                )
            else:
                custom_handler = disconnect_handler

        if bound_coordinator is not None:
            bound_coordinator._dispatch_game_over(game_over_result, game_over_handler)
        elif custom_handler is not None:
            custom_handler(conn)

    def _notify_state(self, state: GameStateProtocol) -> None:
        notifier = self._state_notifier
        if notifier is not None:
            notifier(state)
            return

        self._broadcaster.broadcast_state(state)

    def _notify_game_over(self, result: EngineResult) -> None:
        with self._lock:
            notifier = self._game_over_notifier
        if notifier is not None:
            notifier(result)
            return

        self._broadcaster.broadcast_game_over(result)

    def _notify_error(self, conn: ClientConnection, code: str, message: str) -> None:
        notifier = self._error_notifier
        if notifier is not None:
            notifier(conn, code, message)
            return
        self._error_responder(conn, code, message)


__all__ = [
    "ErrorNotifier",
    "GameOverNotifier",
    "GameSessionRouter",
    "StateNotifier",
]

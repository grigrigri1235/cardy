"""Unit and live-session tests for error formatting and unicast ERROR responses (Issue #24)."""

from __future__ import annotations

import logging
import socket
import time
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GamePhase, GameStateProtocol
from cardy.contracts.errors import (
    EngineError,
    InvalidActionError,
    InvalidCardError,
    InvalidConfigError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.networking.client import CardyClient
from cardy.networking.errors import (
    DEFAULT_ERROR_CODE,
    DEFAULT_ERROR_MESSAGE,
    ErrorPayload,
    ErrorResponder,
    format_error,
    sanitize_error_code,
    sanitize_error_message,
)
from cardy.networking.lobby import LobbyError, LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.serializer import serialize_state_per_player
from cardy.networking.server import CardyServer, ClientConnection, ServerConfig
from cardy.protocol.framing import (
    FrameReader,
    FrameTooLargeError,
    FramingError,
    MalformedFrameError,
    send_message,
)
from cardy.protocol.messages import MessageType, ProtocolMessageError, WireMessage, make_message
from tests.doubles.fake_engine import FakeGameEngine


def _recv_until_type(
    client: CardyClient,
    msg_type: MessageType,
    timeout: float = 3.0,
) -> WireMessage:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        msg = client.receive(timeout=remaining)
        if msg is None:
            continue
        if msg.type is msg_type:
            return msg
    raise AssertionError(
        f"Timed out waiting for {msg_type.value} on client {client.player_id!r}."
    )


def _drain_messages(client: CardyClient, settle_seconds: float = 0.15) -> list[WireMessage]:
    time.sleep(settle_seconds)
    return client.poll_messages()


# ---------------------------------------------------------------------------
# format_error & Sanitization Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "expected_code", "expected_message"),
    [
        (
            OutOfTurnError("It is player-1's turn, not player-2's."),
            "OUT_OF_TURN",
            "It is player-1's turn, not player-2's.",
        ),
        (
            InvalidCardError("Card 'x9' is not in player's hand."),
            "INVALID_CARD",
            "Card 'x9' is not in player's hand.",
        ),
        (
            InvalidActionError("Cannot play card while game is in phase LOBBY."),
            "INVALID_ACTION",
            "Cannot play card while game is in phase LOBBY.",
        ),
        (
            PlayerNotFoundError("Unknown player_id 'player-99'."),
            "PLAYER_NOT_FOUND",
            "Unknown player_id 'player-99'.",
        ),
        (
            InvalidConfigError("max_players must be >= min_players."),
            "INVALID_CONFIG",
            "max_players must be >= min_players.",
        ),
        (
            EngineError("Generic engine failure."),
            "ENGINE_ERROR",
            "Generic engine failure.",
        ),
        (
            EngineError("Custom engine detail.", code="CUSTOM_RULE"),
            "CUSTOM_RULE",
            "Custom engine detail.",
        ),
        (
            LobbyError("Only the host can start the game.", code="NOT_HOST"),
            "NOT_HOST",
            "Only the host can start the game.",
        ),
        (
            LobbyError("At least 2 players are required.", code="NOT_ENOUGH_PLAYERS"),
            "NOT_ENOUGH_PLAYERS",
            "At least 2 players are required.",
        ),
        (
            LobbyError("Lobby is full.", code="LOBBY_FULL"),
            "LOBBY_FULL",
            "Lobby is full.",
        ),
        (
            FrameTooLargeError("Frame size 99999 exceeds 65536."),
            "FRAME_TOO_LARGE",
            "Frame size 99999 exceeds 65536.",
        ),
        (
            MalformedFrameError("Invalid JSON in frame."),
            "INVALID_FRAME",
            "Invalid JSON in frame.",
        ),
        (
            FramingError("Frame transport error."),
            "INVALID_FRAME",
            "Frame transport error.",
        ),
        (
            ProtocolMessageError("Unknown message type: 'PING'."),
            "INVALID_MESSAGE",
            "Unknown message type: 'PING'.",
        ),
        (
            ValueError("Invalid card identifier."),
            "INVALID_ACTION",
            "Invalid card identifier.",
        ),
    ],
)
def test_format_error_maps_known_exceptions(
    exc: BaseException,
    expected_code: str,
    expected_message: str,
) -> None:
    payload = format_error(exc)
    assert isinstance(payload, ErrorPayload)
    assert isinstance(payload, tuple)
    code, message = payload
    assert code == expected_code
    assert message == expected_message
    assert payload.to_dict() == {"code": expected_code, "message": expected_message}


@pytest.mark.parametrize(
    ("exc", "expected_code", "expected_fallback"),
    [
        (OutOfTurnError(""), "OUT_OF_TURN", "It is not your turn."),
        (OutOfTurnError("   \r\n\t  "), "OUT_OF_TURN", "It is not your turn."),
        (InvalidCardError("\x00\x1f  "), "INVALID_CARD", "The selected card cannot be played."),
        (
            InvalidActionError("   "),
            "INVALID_ACTION",
            "That action is not valid in the current game state.",
        ),
        (LobbyError("", code="NOT_HOST"), "NOT_HOST", "Only the host can perform this action."),
        (
            LobbyError("   ", code="NOT_ENOUGH_PLAYERS"),
            "NOT_ENOUGH_PLAYERS",
            "Not enough players to start the game.",
        ),
        (FrameTooLargeError(""), "FRAME_TOO_LARGE", "Message exceeds maximum allowed size."),
        (MalformedFrameError("  \n "), "INVALID_FRAME", "Malformed message frame."),
        (ProtocolMessageError(""), "INVALID_MESSAGE", "Invalid protocol message."),
    ],
)
def test_format_error_provides_clean_fallbacks_for_empty_messages(
    exc: BaseException,
    expected_code: str,
    expected_fallback: str,
) -> None:
    payload = format_error(exc)
    assert payload.code == expected_code
    assert payload.message == expected_fallback


@pytest.mark.parametrize(
    "unexpected_exc",
    [
        RuntimeError(
            "Traceback (most recent call last):\n"
            '  File "C:\\Users\\admin\\cardy\\secret_engine.py", line 42, in handle\n'
            "KeyError: 'db_password'"
        ),
        KeyError("internal_secret_token"),
        OSError(r"C:\Windows\System32\config\secret.json access denied"),
        ZeroDivisionError("division by zero"),
        TypeError("unsupported operand type(s) for +: 'NoneType' and 'int'"),
    ],
)
def test_format_error_sanitizes_unexpected_exceptions_without_leaking_details(
    unexpected_exc: BaseException,
) -> None:
    payload = format_error(unexpected_exc)
    assert payload.code == DEFAULT_ERROR_CODE
    assert payload.message == DEFAULT_ERROR_MESSAGE
    assert "Traceback" not in payload.message
    assert "secret" not in payload.message
    assert "C:\\" not in payload.message
    assert "System32" not in payload.message
    assert "division by zero" not in payload.message
    assert "NoneType" not in payload.message


def test_format_error_strips_accidental_traceback_from_known_exception() -> None:
    exc = InvalidActionError(
        'Traceback (most recent call last): File "C:\\app\\server.py", line 99, in run'
    )
    payload = format_error(exc)
    assert payload.code == "INVALID_ACTION"
    assert payload.message == "That action is not valid in the current game state."
    assert "Traceback" not in payload.message
    assert "server.py" not in payload.message


def test_sanitize_whitespace_control_chars_and_bounds_length() -> None:
    normalized = sanitize_error_message("  Cannot\r\n\tplay\x00card  \x1f  here.  ")
    assert normalized == "Cannot play card here."

    long_text = "A" * 1000
    bounded = sanitize_error_message(long_text, max_length=40)
    assert len(bounded) == 40
    assert bounded.endswith("...")
    assert bounded == ("A" * 37) + "..."

    tiny = sanitize_error_message("ABCDEF", max_length=3)
    assert tiny == "ABC"

    with pytest.raises(ValueError):
        sanitize_error_message("ok", max_length=0)
    with pytest.raises(ValueError):
        sanitize_error_message("ok", max_length=True)  # type: ignore[arg-type]

    assert sanitize_error_code("  not_host \n ") == "NOT_HOST"
    assert sanitize_error_code("invalid code!") == "INVALID_CODE"
    assert sanitize_error_code("", default_code="fallback_code") == "FALLBACK_CODE"
    assert sanitize_error_code(None) == DEFAULT_ERROR_CODE


def test_format_error_respects_custom_default_code_and_max_message_length() -> None:
    payload = format_error(
        RuntimeError("boom"),
        default_code="server_fault",
        max_message_length=20,
    )
    assert payload.code == "SERVER_FAULT"
    assert len(payload.message) <= 20

    long_err = InvalidCardError("Card " + ("X" * 200))
    bounded = format_error(long_err, max_message_length=32)
    assert bounded.code == "INVALID_CARD"
    assert len(bounded.message) == 32
    assert bounded.message.endswith("...")


# ---------------------------------------------------------------------------
# ErrorResponder Unit & Edge-Case Tests
# ---------------------------------------------------------------------------


def test_error_responder_validation_and_missing_connection_handling() -> None:
    with pytest.raises(TypeError):
        ErrorResponder(None)  # type: ignore[arg-type]

    server = CardyServer(socket_timeout=0.05)
    with pytest.raises(ValueError):
        ErrorResponder(server, max_message_length=0)
    with pytest.raises(ValueError):
        ErrorResponder(server, max_message_length=False)  # type: ignore[arg-type]

    responder = ErrorResponder(server, default_code="INTERNAL_ERROR", max_message_length=128)
    assert responder.server is server
    assert responder.default_code == "INTERNAL_ERROR"
    assert responder.max_message_length == 128

    assert responder.send_error("", "OUT_OF_TURN", "nope") is False
    assert responder.send_error("conn-does-not-exist", "OUT_OF_TURN", "nope") is False
    assert responder.send_exception("conn-does-not-exist", OutOfTurnError("nope")) is False


def test_error_responder_call_supports_router_signature_and_exception_signature(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sent_calls: list[tuple[str, str, str]] = []

    class _SpyServer:
        def send_error(self, conn_id: str, code: str, message: str) -> bool:
            sent_calls.append((conn_id, code, message))
            return True

    responder = ErrorResponder(_SpyServer())  # type: ignore[arg-type]
    fake_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        conn = ClientConnection(conn_id="conn-7", sock=fake_sock, addr=("127.0.0.1", 5000))

        # 3-arg signature matching GameSessionRouter's ErrorNotifier = Callable[[ClientConnection, str, str], None]
        responder(conn, "OUT_OF_TURN", "  Wait\nfor\tyour turn.  ")
        assert sent_calls[-1] == ("conn-7", "OUT_OF_TURN", "Wait for your turn.")

        # 2-arg exception signature
        responder(conn, LobbyError("Only host can start.", code="NOT_HOST"))
        assert sent_calls[-1] == ("conn-7", "NOT_HOST", "Only host can start.")

        # Unexpected RuntimeError logs warning and sanitizes message
        with caplog.at_level(logging.WARNING):
            responder(conn, RuntimeError(r"C:\secret\db.sqlite failed"))
        assert sent_calls[-1] == ("conn-7", "INTERNAL_ERROR", "Internal server error.")
        assert "RuntimeError" in caplog.text
        assert "secret" not in sent_calls[-1][2]
    finally:
        fake_sock.close()


def test_error_responder_handles_small_max_frame_bytes_gracefully() -> None:
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, max_frame_bytes=128, socket_timeout=0.05))
    responder = ErrorResponder(server)

    with server:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3.0)
        sock.connect((server.host, server.port))
        try:
            reader = FrameReader(max_bytes=128)
            send_message(sock, make_message(MessageType.JOIN, {"username": "Tiny"}))
            welcome = reader.recv_message(sock)
            assert welcome is not None and welcome["type"] == "WELCOME"

            conns = server.connections
            assert len(conns) == 1
            long_msg = "X" * 200
            sent = responder.send_error(conns[0].conn_id, "INVALID_ACTION", long_msg)
            assert sent is True

            err = reader.recv_message(sock)
            assert err is not None
            assert err["type"] == "ERROR"
            assert err["payload"]["code"] == "INVALID_ACTION"
            assert len(err["payload"]["message"]) <= 128
        finally:
            sock.close()


# ---------------------------------------------------------------------------
# Live Integration: ErrorResponder + GameSessionRouter + FakeGameEngine
# ---------------------------------------------------------------------------


def _start_routed_session(
    *,
    hands: dict[str, list[str]] | None = None,
    min_players: int = 2,
    max_players: int = 4,
) -> tuple[
    CardyServer,
    FakeGameEngine,
    LobbyManager,
    GameSessionRouter,
    ErrorResponder,
    list[GameStateProtocol],
    list[EngineResult],
]:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=2,
        min_players=min_players,
        max_players=max_players,
        game_name="error-responder-integration",
    )
    server = CardyServer(socket_timeout=0.05)
    engine = FakeGameEngine(config=config, hands=hands, cards_per_player=2)
    lobby = LobbyManager(config)

    broadcasted_states: list[GameStateProtocol] = []
    broadcasted_game_overs: list[EngineResult] = []

    def state_notifier(state: GameStateProtocol) -> None:
        broadcasted_states.append(state)
        per_player = serialize_state_per_player(state)
        server.broadcast_per_connection(
            lambda conn: (
                (MessageType.STATE_UPDATE, per_player[conn.player_id])
                if conn.player_id in per_player
                else None
            ),
            joined_only=True,
        )

    def game_over_notifier(result: EngineResult) -> None:
        broadcasted_game_overs.append(result)
        server.broadcast_raw(
            MessageType.GAME_OVER,
            {
                "phase": result.state.phase.value,
                "reason": result.reason,
                "winner_id": result.winner_id,
                "winner_username": "Alice",
            },
            joined_only=True,
        )

    router = GameSessionRouter(
        server,
        engine,
        lobby,
        state_notifier=state_notifier,
        game_over_notifier=game_over_notifier,
    )
    responder = ErrorResponder(server)
    responder.attach_to_router(router)
    return server, engine, lobby, router, responder, broadcasted_states, broadcasted_game_overs


def test_rejected_actions_send_unicast_error_only_without_broadcasting_state() -> None:
    server, engine, lobby, _router, _responder, states_seen, game_overs_seen = _start_routed_session(
        hands={"player-1": ["a1"], "player-2": ["b1", "b2"]},
    )

    with server:
        with CardyClient() as alice, CardyClient() as bob:
            alice.connect(server.host, server.port, "Alice")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)

            # 1. Host tries START_GAME with only 1 player -> NOT_ENOUGH_PLAYERS (unicast)
            alice.send_start_game()
            err_min = _recv_until_type(alice, MessageType.ERROR)
            assert err_min.payload["code"] == "NOT_ENOUGH_PLAYERS"
            assert states_seen == []

            # Bob joins
            bob.connect(server.host, server.port, "Bob")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)

            # 2. Non-host Bob tries START_GAME -> NOT_HOST only to Bob; Alice receives nothing
            bob.send_start_game()
            err_not_host = _recv_until_type(bob, MessageType.ERROR)
            assert err_not_host.payload["code"] == "NOT_HOST"
            assert _drain_messages(alice) == []
            assert states_seen == []
            assert lobby.phase is GamePhase.LOBBY

            # 3. Host starts the game -> both receive initial STATE_UPDATE
            alice.send_start_game()
            _recv_until_type(alice, MessageType.STATE_UPDATE)
            _recv_until_type(bob, MessageType.STATE_UPDATE)
            assert len(states_seen) == 1

            # 4. Out-of-turn ACTION by Bob -> OUT_OF_TURN only to Bob; Alice gets NO ERROR & NO STATE_UPDATE
            bob.send_action("play", {"card_ids": ["b1"]})
            err_turn = _recv_until_type(bob, MessageType.ERROR)
            assert err_turn.payload["code"] == "OUT_OF_TURN"
            assert _drain_messages(alice) == []
            assert len(states_seen) == 1
            assert engine.get_state().active_player_id == "player-1"

            # 5. Active player Alice plays invalid card -> INVALID_CARD only to Alice; Bob gets NO ERROR & NO STATE_UPDATE
            alice.send_action("play", {"card_ids": ["not-owned"]})
            err_card = _recv_until_type(alice, MessageType.ERROR)
            assert err_card.payload["code"] == "INVALID_CARD"
            assert _drain_messages(bob) == []
            assert len(states_seen) == 1
            assert engine.get_state().active_player_id == "player-1"

            # 6. Unjoined raw TCP client tries ACTION -> HANDSHAKE_REQUIRED only to raw client
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.settimeout(3.0)
            raw_sock.connect((server.host, server.port))
            try:
                raw_reader = FrameReader()
                send_message(raw_sock, make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_ids": ["a1"]}}))
                raw_err = raw_reader.recv_message(raw_sock)
                assert raw_err is not None and raw_err["type"] == "ERROR"
                assert raw_err["payload"]["code"] == "HANDSHAKE_REQUIRED"
            finally:
                raw_sock.close()
            assert _drain_messages(alice) == []
            assert _drain_messages(bob) == []
            assert len(states_seen) == 1

            # 7. Alice plays winning card -> GAME_OVER broadcast to both
            alice.send_action("play", {"card_ids": ["a1"]})
            _recv_until_type(alice, MessageType.GAME_OVER)
            _recv_until_type(bob, MessageType.GAME_OVER)
            assert len(game_overs_seen) == 1
            assert lobby.phase is GamePhase.FINISHED

            # 8. Post-GAME_OVER play by Bob -> INVALID_ACTION only to Bob
            bob.send_action("play", {"card_ids": ["b1"]})
            err_finished = _recv_until_type(bob, MessageType.ERROR)
            assert err_finished.payload["code"] == "INVALID_ACTION"
            assert _drain_messages(alice) == []
            assert len(states_seen) == 1
            assert len(game_overs_seen) == 1


def test_rejected_action_messages_send_unicast_error_only() -> None:
    server, engine, _lobby, _router, _responder, states_seen, _overs = _start_routed_session(
        hands={"player-1": ["a1", "a2"], "player-2": ["b1", "b2"]},
    )

    with server:
        with CardyClient() as alice, CardyClient() as bob:
            alice.connect(server.host, server.port, "Alice")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            bob.connect(server.host, server.port, "Bob")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            alice.send_start_game()
            _recv_until_type(alice, MessageType.STATE_UPDATE)
            _recv_until_type(bob, MessageType.STATE_UPDATE)
            assert len(states_seen) == 1

            # Out-of-turn ACTION play by Bob -> OUT_OF_TURN to Bob only.
            bob.send_action("play", {"card_ids": ["b1"]})
            err_turn = _recv_until_type(bob, MessageType.ERROR)
            assert err_turn.payload["code"] == "OUT_OF_TURN"
            assert _drain_messages(alice) == []

            # Alice passes on an empty table -> INVALID_ACTION to Alice only.
            alice.send_action("pass")
            err_pass = _recv_until_type(alice, MessageType.ERROR)
            assert err_pass.payload["code"] == "INVALID_ACTION"
            assert _drain_messages(bob) == []

            # Alice plays a card she does not own -> INVALID_CARD to Alice only.
            alice.send_action("play", {"card_ids": ["a1", "not-owned"]})
            err_card = _recv_until_type(alice, MessageType.ERROR)
            assert err_card.payload["code"] == "INVALID_CARD"
            assert _drain_messages(bob) == []

            assert len(states_seen) == 1
            assert engine.get_state().active_player_id == "player-1"
            assert len(engine.get_state().players[0].hand) == 2


def test_error_responder_unicasts_framing_protocol_and_unexpected_errors_live() -> None:
    server, _engine, _lobby, router, responder, _states, _game_overs = _start_routed_session()

    # Inject a custom handler that simulates an internal crash and delegates via ErrorResponder
    def _crashing_handler(conn: ClientConnection, _msg: WireMessage) -> None:
        try:
            raise RuntimeError(r"Database failure at C:\private\keys.pem")
        except Exception as exc:
            responder.send_exception(conn.conn_id, exc)

    with server:
        with CardyClient() as alice, CardyClient() as bob:
            alice.connect(server.host, server.port, "Alice")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            bob.connect(server.host, server.port, "Bob")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)

            # Malformed JSON frame from a raw client -> INVALID_FRAME unicast only to offender
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.settimeout(3.0)
            raw_sock.connect((server.host, server.port))
            try:
                raw_reader = FrameReader()
                raw_sock.sendall(b"{bad json\n")
                err_frame = raw_reader.recv_message(raw_sock)
                assert err_frame is not None and err_frame["type"] == "ERROR"
                assert err_frame["payload"]["code"] == "INVALID_FRAME"

                # Invalid message envelope -> INVALID_MESSAGE unicast only to offender
                send_message(raw_sock, {"type": "UNKNOWN_CMD", "payload": {}})
                err_msg = raw_reader.recv_message(raw_sock)
                assert err_msg is not None and err_msg["type"] == "ERROR"
                assert err_msg["payload"]["code"] == "INVALID_MESSAGE"
            finally:
                raw_sock.close()

            assert _drain_messages(alice) == []
            assert _drain_messages(bob) == []

            # Simulate unexpected RuntimeError inside a command handler -> clean INTERNAL_ERROR to Alice only
            server.register_handler(MessageType.ACTION, _crashing_handler)
            alice.send_action("play", {"card_ids": ["a1"]})
            err_internal = _recv_until_type(alice, MessageType.ERROR)
            assert err_internal.payload == {
                "code": "INTERNAL_ERROR",
                "message": "Internal server error.",
            }
            assert "private" not in err_internal.payload["message"]
            assert _drain_messages(bob) == []
            assert router.is_attached is True

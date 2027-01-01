"""Integration tests for Epic #21: State Serialization, Broadcast Sync & Error Responses.

Exercises real localhost TCP multi-client flows combining:
- ``CardyServer`` (127.0.0.1 + ephemeral port)
- ``LobbyManager`` (3-player registration & host validation)
- ``GameSessionRouter`` using default ``StateBroadcaster`` (#23) & ``ErrorResponder`` (#24)
- ``serialize_state_for_player`` / ``serialize_game_over`` (#22)
- ``FakeGameEngine`` + 3 ``CardyClient`` instances
"""

from __future__ import annotations

import json
import socket
import time
from typing import Any

import cardy.networking as networking
from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.networking import (
    CardyClient,
    CardyServer,
    ErrorPayload,
    ErrorResponder,
    GameSessionRouter,
    LobbyManager,
    ServerConfig,
    StateBroadcaster,
    format_error,
    sanitize_error_code,
    sanitize_error_message,
    serialize_card,
    serialize_game_over,
    serialize_state_for_player,
    serialize_state_per_player,
)
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message
from tests.doubles.fake_engine import FakeGameEngine, wire_card


def _recv_until_type(
    client: CardyClient,
    msg_type: MessageType,
    timeout: float = 3.0,
) -> WireMessage:
    """Wait until *msg_type* arrives on *client*."""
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


def _drain_messages(client: CardyClient, settle_seconds: float = 0.12) -> list[WireMessage]:
    """Wait briefly and drain any queued messages on *client*."""
    time.sleep(settle_seconds)
    return client.poll_messages()


def _create_epic21_stack(
    *,
    hands: dict[str, list[str]] | None = None,
    min_players: int = 3,
    max_players: int = 4,
    initial_hand_size: int = 2,
) -> tuple[CardyServer, LobbyManager, FakeGameEngine, GameSessionRouter]:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=initial_hand_size,
        min_players=min_players,
        max_players=max_players,
        game_name="epic21-state-sync",
    )
    server = CardyServer(
        ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05)
    )
    lobby = LobbyManager(config)
    engine = FakeGameEngine(
        config=config,
        hands=hands,
        cards_per_player=initial_hand_size,
    )
    # Default GameSessionRouter must wire StateBroadcaster and ErrorResponder automatically.
    router = GameSessionRouter(server, engine, lobby)
    return server, lobby, engine, router


def test_networking_package_exports_all_epic21_symbols() -> None:
    expected_m2 = {
        "ErrorPayload",
        "ErrorResponder",
        "StateBroadcaster",
        "format_error",
        "sanitize_error_code",
        "sanitize_error_message",
        "serialize_card",
        "serialize_game_over",
        "serialize_state_for_player",
        "serialize_state_per_player",
    }
    assert expected_m2.issubset(set(networking.__all__))
    for symbol in expected_m2:
        assert hasattr(networking, symbol)

    assert ErrorPayload is networking.ErrorPayload
    assert ErrorResponder is networking.ErrorResponder
    assert StateBroadcaster is networking.StateBroadcaster
    assert format_error is networking.format_error
    assert sanitize_error_code is networking.sanitize_error_code
    assert sanitize_error_message is networking.sanitize_error_message
    assert serialize_card is networking.serialize_card
    assert serialize_game_over is networking.serialize_game_over
    assert serialize_state_for_player is networking.serialize_state_for_player
    assert serialize_state_per_player is networking.serialize_state_per_player


def test_router_wires_default_broadcaster_and_error_responder_with_welcome_before_lobby_update() -> None:
    server, _lobby, _engine, router = _create_epic21_stack(min_players=2, max_players=4)
    assert isinstance(router.broadcaster, StateBroadcaster)
    assert isinstance(router.error_responder, ErrorResponder)

    with server:
        # Raw TCP verification that WELCOME is always framed before LOBBY_UPDATE on JOIN
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3.0)
        sock.connect(("127.0.0.1", server.port))
        try:
            reader = FrameReader()
            send_message(sock, make_message(MessageType.JOIN, {"username": "Alice"}))
            first = reader.recv_message(sock)
            second = reader.recv_message(sock)
            assert first is not None and first["type"] == "WELCOME"
            assert first["payload"] == {
                "player_id": "player-1",
                "username": "Alice",
                "is_host": True,
            }
            assert second is not None and second["type"] == "LOBBY_UPDATE"
            assert second["payload"]["players"] == [
                {"player_id": "player-1", "username": "Alice", "is_host": True}
            ]
        finally:
            sock.close()


def test_multi_client_lobby_sync_individualized_state_isolation_errors_and_game_over() -> None:
    hands = {
        "player-1": ["alice-c1", "alice-c2"],
        "player-2": ["bob-c1", "bob-c2"],
        "player-3": ["carol-c1"],
    }
    server, lobby, engine, _router = _create_epic21_stack(
        hands=hands,
        min_players=3,
        max_players=4,
        initial_hand_size=2,
    )

    with server:
        with CardyClient() as alice, CardyClient() as bob, CardyClient() as carol:
            # 1. Lobby joins push LOBBY_UPDATE to all connected clients
            alice.connect("127.0.0.1", server.port, "Alice")
            lu_a1 = _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            assert [p["username"] for p in lu_a1.payload["players"]] == ["Alice"]

            bob.connect("127.0.0.1", server.port, "Bob")
            lu_a2 = _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            lu_b2 = _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            assert lu_a2.payload == lu_b2.payload
            assert [p["username"] for p in lu_b2.payload["players"]] == ["Alice", "Bob"]

            carol.connect("127.0.0.1", server.port, "Carol")
            lu_a3 = _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            lu_b3 = _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            lu_c3 = _recv_until_type(carol, MessageType.LOBBY_UPDATE)
            assert lu_a3.payload == lu_b3.payload == lu_c3.payload
            assert [p["username"] for p in lu_c3.payload["players"]] == [
                "Alice",
                "Bob",
                "Carol",
            ]
            assert lu_c3.payload["host_id"] == alice.player_id

            # 2. Non-host START_GAME returns unicast ERROR to Bob with NO state broadcast
            bob.send_start_game()
            err_not_host = _recv_until_type(bob, MessageType.ERROR)
            assert err_not_host.payload["code"] == "NOT_HOST"
            assert isinstance(err_not_host.payload["message"], str)
            assert err_not_host.payload["message"]
            assert _drain_messages(alice) == []
            assert _drain_messages(carol) == []
            assert lobby.phase is GamePhase.LOBBY

            # 3. Host START_GAME pushes individualized STATE_UPDATE to all 3 clients
            alice.send_start_game()
            st_a = _recv_until_type(alice, MessageType.STATE_UPDATE).payload
            st_b = _recv_until_type(bob, MessageType.STATE_UPDATE).payload
            st_c = _recv_until_type(carol, MessageType.STATE_UPDATE).payload

            assert lobby.phase is GamePhase.PLAYING
            expected_players_init = [
                {"player_id": "player-1", "username": "Alice", "card_count": 2, "is_active": True, "tags": []},
                {"player_id": "player-2", "username": "Bob", "card_count": 2, "is_active": False, "tags": []},
                {"player_id": "player-3", "username": "Carol", "card_count": 1, "is_active": False, "tags": []},
            ]
            for payload in (st_a, st_b, st_c):
                assert payload["phase"] == "PLAYING"
                assert payload["active_player_id"] == "player-1"
                assert payload["winner_id"] is None
                assert payload["table"] == {"cards": [], "top_card": None, "count": 0}
                assert payload["players"] == expected_players_init
                for entry in payload["players"]:
                    assert set(entry.keys()) == {
                        "player_id",
                        "username",
                        "card_count",
                        "is_active",
                        "tags",
                    }

            assert st_a["you"] == {
                "player_id": "player-1",
                "username": "Alice",
                "hand": [wire_card("alice-c1"), wire_card("alice-c2")], "available_actions": [
                    {"action_type": "play", "kind": "card_selection", "style": "primary",
                     "choice_id": None, "options": [], "label": "Play Card", "playable_card_ids": ["alice-c1", "alice-c2"], "min_cards": 1, "max_cards": 2, "params_schema": None},
                    {"action_type": "pass", "kind": "simple", "style": "secondary",
                     "choice_id": None, "options": [], "label": "Pass", "playable_card_ids": [], "min_cards": None, "max_cards": None, "params_schema": None},
                ],
            }
            assert st_b["you"] == {
                "player_id": "player-2",
                "username": "Bob",
                "hand": [wire_card("bob-c1"), wire_card("bob-c2")], "available_actions": [],
            }
            assert st_c["you"] == {
                "player_id": "player-3",
                "username": "Carol",
                "hand": [wire_card("carol-c1")], "available_actions": [],
            }

            # Verify strict hand secrecy at raw JSON serialization boundary
            _assert_no_opponent_card_ids(st_a, forbidden=("bob-c1", "bob-c2", "carol-c1"))
            _assert_no_opponent_card_ids(st_b, forbidden=("alice-c1", "alice-c2", "carol-c1"))
            _assert_no_opponent_card_ids(st_c, forbidden=("alice-c1", "alice-c2", "bob-c1", "bob-c2"))

            # 4. Out-of-turn ACTION by Carol -> ERROR unicast to Carol, NO state broadcast
            carol.send_action("play", {"card_ids": ["carol-c1"]})
            err_turn = _recv_until_type(carol, MessageType.ERROR)
            assert err_turn.payload["code"] == "OUT_OF_TURN"
            assert _drain_messages(alice) == []
            assert _drain_messages(bob) == []
            assert _drain_messages(carol) == []

            # 5. Invalid card by active player Alice -> ERROR unicast to Alice, NO state broadcast
            alice.send_action("play", {"card_ids": ["nonexistent-card"]})
            err_card = _recv_until_type(alice, MessageType.ERROR)
            assert err_card.payload["code"] == "INVALID_CARD"
            assert _drain_messages(alice) == []
            assert _drain_messages(bob) == []
            assert _drain_messages(carol) == []

            # 6. Malformed frame & invalid protocol message on separate TCP socket -> unicast ERROR only
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.settimeout(3.0)
            raw_sock.connect(("127.0.0.1", server.port))
            try:
                raw_reader = FrameReader()
                raw_sock.sendall(b"{not valid json\n")
                err_frame = raw_reader.recv_message(raw_sock)
                assert err_frame is not None and err_frame["type"] == "ERROR"
                assert err_frame["payload"]["code"] == "INVALID_FRAME"

                send_message(raw_sock, {"type": "NO_SUCH_COMMAND", "payload": {}})
                err_proto = raw_reader.recv_message(raw_sock)
                assert err_proto is not None and err_proto["type"] == "ERROR"
                assert err_proto["payload"]["code"] == "INVALID_MESSAGE"
            finally:
                raw_sock.close()

            assert _drain_messages(alice) == []
            assert _drain_messages(bob) == []
            assert _drain_messages(carol) == []

            # 7. Valid ACTION by Alice -> individualized STATE_UPDATE pushed to all 3 clients
            alice.send_action("play", {"card_ids": ["alice-c1"]})
            s2_a = _recv_until_type(alice, MessageType.STATE_UPDATE).payload
            s2_b = _recv_until_type(bob, MessageType.STATE_UPDATE).payload
            s2_c = _recv_until_type(carol, MessageType.STATE_UPDATE).payload

            expected_players_turn2 = [
                {"player_id": "player-1", "username": "Alice", "card_count": 1, "is_active": False, "tags": []},
                {"player_id": "player-2", "username": "Bob", "card_count": 2, "is_active": True, "tags": []},
                {"player_id": "player-3", "username": "Carol", "card_count": 1, "is_active": False, "tags": []},
            ]
            for payload in (s2_a, s2_b, s2_c):
                assert payload["active_player_id"] == "player-2"
                assert payload["table"] == {
                    "cards": [wire_card("alice-c1")],
                    "top_card": wire_card("alice-c1"),
                    "count": 1,
                }
                assert payload["players"] == expected_players_turn2

            assert s2_a["you"]["hand"] == [wire_card("alice-c2")]
            assert s2_b["you"]["hand"] == [wire_card("bob-c1"), wire_card("bob-c2")]
            assert s2_c["you"]["hand"] == [wire_card("carol-c1")]
            _assert_no_opponent_card_ids(s2_a, forbidden=("bob-c1", "bob-c2", "carol-c1"))
            _assert_no_opponent_card_ids(s2_b, forbidden=("alice-c2", "carol-c1"))
            _assert_no_opponent_card_ids(s2_c, forbidden=("alice-c2", "bob-c1", "bob-c2"))

            # 8. Valid ACTION by Bob -> turn advances to Carol
            bob.send_action("play", {"card_ids": ["bob-c2"]})
            s3_a = _recv_until_type(alice, MessageType.STATE_UPDATE).payload
            s3_b = _recv_until_type(bob, MessageType.STATE_UPDATE).payload
            s3_c = _recv_until_type(carol, MessageType.STATE_UPDATE).payload

            for payload in (s3_a, s3_b, s3_c):
                assert payload["active_player_id"] == "player-3"
                assert payload["table"] == {
                    "cards": [wire_card("alice-c1"), wire_card("bob-c2")],
                    "top_card": wire_card("bob-c2"),
                    "count": 2,
                }

            assert s3_b["you"]["hand"] == [wire_card("bob-c1")]
            _assert_no_opponent_card_ids(s3_a, forbidden=("bob-c1", "carol-c1"))
            _assert_no_opponent_card_ids(s3_b, forbidden=("alice-c2", "carol-c1"))
            _assert_no_opponent_card_ids(s3_c, forbidden=("alice-c2", "bob-c1"))

            # 9. Carol plays her final card -> GAME_OVER pushed to all 3 clients
            carol.send_action("play", {"card_ids": ["carol-c1"]})
            go_a = _recv_until_type(alice, MessageType.GAME_OVER).payload
            go_b = _recv_until_type(bob, MessageType.GAME_OVER).payload
            go_c = _recv_until_type(carol, MessageType.GAME_OVER).payload

            expected_game_over = {
                "phase": "FINISHED",
                "reason": "empty_hand",
                "winner_id": "player-3",
                "winner_username": "Carol",
            }
            assert go_a == expected_game_over
            assert go_b == expected_game_over
            assert go_c == expected_game_over
            assert lobby.phase is GamePhase.FINISHED
            assert engine.get_state().phase is GamePhase.FINISHED

            # 10. Post-GAME_OVER play attempt returns unicast ERROR with NO broadcast
            alice.send_action("play", {"card_ids": ["alice-c2"]})
            err_post = _recv_until_type(alice, MessageType.ERROR)
            assert err_post.payload["code"] == "INVALID_ACTION"
            assert _drain_messages(bob) == []
            assert _drain_messages(carol) == []


def test_default_router_error_responder_sanitizes_control_chars_and_tracebacks() -> None:
    server, _lobby, engine, _router = _create_epic21_stack(min_players=2, max_players=4)

    class _LeakyErrorEngine:
        def start_game(self, players: Any) -> Any:
            return engine.start_game(players)

        def handle_action(self, _action: Any) -> Any:
            raise RuntimeError(
                'Traceback (most recent call last): File "C:\\secret\\engine.py", line 9'
            )

        def remove_player(self, player_id: str) -> Any:
            return engine.remove_player(player_id)

        def get_state(self) -> Any:
            return engine.get_state()

    # Replace engine on router via fresh stack using leaky engine
    config = GameConfig(
        deck_size=52,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        game_name="leaky-error-test",
    )
    server2 = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby2 = LobbyManager(config)
    GameSessionRouter(server2, _LeakyErrorEngine(), lobby2)  # type: ignore[arg-type]

    with server2:
        with CardyClient() as alice, CardyClient() as bob:
            alice.connect("127.0.0.1", server2.port, "Alice")
            bob.connect("127.0.0.1", server2.port, "Bob")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)

            alice.send_start_game()
            _recv_until_type(alice, MessageType.STATE_UPDATE)
            _recv_until_type(bob, MessageType.STATE_UPDATE)

            # Unhandled RuntimeError in engine must produce clean INTERNAL_ERROR without leaking traceback
            alice.send_action("play", {"card_ids": ["c-0-0"]})
            err_msg = _recv_until_type(alice, MessageType.ERROR)
            assert err_msg.payload == {
                "code": "INTERNAL_ERROR",
                "message": "Internal server error.",
            }
            assert "Traceback" not in err_msg.payload["message"]
            assert "secret" not in err_msg.payload["message"]
            assert _drain_messages(bob) == []


def _assert_no_opponent_card_ids(
    state_payload: dict[str, Any],
    *,
    forbidden: tuple[str, ...],
) -> None:
    encoded = json.dumps(state_payload)
    for card_id in forbidden:
        assert card_id not in encoded

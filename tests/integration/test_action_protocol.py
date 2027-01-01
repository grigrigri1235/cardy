"""Integration tests for the unified ACTION protocol over real localhost TCP (#90).

Uses ``CardyServer`` + ``GameSessionRouter`` + ``FakeGameEngine`` with three
``CardyClient`` instances. Waits use message-driven helpers, never fixed sleeps.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.networking import (
    CardyClient,
    CardyServer,
    GameSessionRouter,
    LobbyManager,
    ServerConfig,
)
from cardy.protocol.messages import MessageType, WireMessage
from tests.doubles.fake_engine import FakeGameEngine, wire_card

HANDS = {
    "player-1": ["a1", "a2", "a3"],
    "player-2": ["b1", "b2"],
    "player-3": ["c1", "c2"],
}


def _next_message(client: CardyClient, timeout: float = 3.0) -> WireMessage:
    """Return the very next message on *client* (strict order, no skipping)."""
    msg = client.receive(timeout=timeout)
    if msg is None:
        raise AssertionError(f"Timed out waiting for a message on {client.player_id!r}.")
    return msg


def _recv_until_type(
    client: CardyClient, msg_type: MessageType, timeout: float = 3.0
) -> WireMessage:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msg = client.receive(timeout=max(0.05, deadline - time.monotonic()))
        if msg is not None and msg.type is msg_type:
            return msg
    raise AssertionError(f"Timed out waiting for {msg_type.value} on {client.player_id!r}.")


@contextmanager
def _started_game() -> Iterator[tuple[CardyClient, CardyClient, CardyClient]]:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=3,
        min_players=3,
        max_players=4,
        game_name="action-protocol",
    )
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby = LobbyManager(config)
    engine = FakeGameEngine(config=config, hands=HANDS, cards_per_player=3)
    GameSessionRouter(server, engine, lobby)
    with server, CardyClient() as alice, CardyClient() as bob, CardyClient() as carol:
        alice.connect("127.0.0.1", server.port, "Alice")
        bob.connect("127.0.0.1", server.port, "Bob")
        carol.connect("127.0.0.1", server.port, "Carol")
        # Wait until the lobby holds all three players before starting.
        for client in (alice, bob, carol):
            while True:
                lu = _recv_until_type(client, MessageType.LOBBY_UPDATE)
                if len(lu.payload["players"]) == 3:
                    break
        alice.send_start_game()
        for client in (alice, bob, carol):
            state = _recv_until_type(client, MessageType.STATE_UPDATE).payload
            assert state["active_player_id"] == "player-1"
            assert state["last_action"] is None
        yield alice, bob, carol


def _states(*clients: CardyClient) -> list[dict[str, Any]]:
    """Next message on each client must be a STATE_UPDATE; return payloads."""
    payloads = []
    for client in clients:
        msg = _next_message(client)
        assert msg.type is MessageType.STATE_UPDATE, msg
        payloads.append(msg.payload)
    return payloads


def _tags(state: dict[str, Any]) -> dict[str, bool]:
    return {p["player_id"]: p["tags"] for p in state["players"]}


def test_action_play_updates_table_and_hand_for_all_clients() -> None:
    with _started_game() as (alice, bob, carol):
        alice.send_action("play", {"card_ids": ["a1", "a2"]})
        st_a, st_b, st_c = _states(alice, bob, carol)

        for st in (st_a, st_b, st_c):
            assert st["active_player_id"] == "player-2"
            assert st["table"]["count"] == 2
            assert [c["card_id"] for c in st["table"]["cards"]] == ["a1", "a2"]
        assert st_a["you"]["hand"] == [wire_card("a3")]
        assert next(p for p in st_b["players"] if p["player_id"] == "player-1")["card_count"] == 1


def test_action_pass_advances_turn_and_marks_player_tags() -> None:
    with _started_game() as (alice, bob, carol):
        alice.send_action("play", {"card_ids": ["a1"]})
        _states(alice, bob, carol)

        bob.send_action("pass")
        for st in _states(alice, bob, carol):
            assert st["active_player_id"] == "player-3"
            assert st["table"]["count"] == 1
            assert not any(_tags(st).values())
            assert st["last_action"]["action_type"] == "pass"
            assert st["last_action"]["player_id"] == "player-2"


def test_pass_on_empty_table_errors_only_the_sender() -> None:
    with _started_game() as (alice, bob, carol):
        alice.send_action("pass")
        err = _next_message(alice)
        assert err.type is MessageType.ERROR
        assert err.payload["code"] == "INVALID_ACTION"

        # Ordering proof of "no broadcast": the next message the others see is
        # the state caused by Alice's following valid play, not by the pass.
        alice.send_action("play", {"card_ids": ["a1"]})
        _next_message_is_play = _states(alice, bob, carol)
        for st in _next_message_is_play:
            assert st["last_action"]["action_type"] == "play"
            assert st["table"]["count"] == 1


def test_out_of_turn_action_errors_only_the_sender() -> None:
    with _started_game() as (alice, bob, carol):
        carol.send_action("play", {"card_ids": ["c1"]})
        err = _next_message(carol)
        assert err.type is MessageType.ERROR
        assert err.payload["code"] == "OUT_OF_TURN"

        alice.send_action("play", {"card_ids": ["a1"]})
        for st in _states(alice, bob, carol):
            assert st["last_action"]["player_id"] == "player-1"


def test_invalid_card_in_action_play_errors_only_the_sender() -> None:
    with _started_game() as (alice, bob, carol):
        alice.send_action("play", {"card_ids": ["a1", "not-a-card"]})
        err = _next_message(alice)
        assert err.type is MessageType.ERROR

        alice.send_action("play", {"card_ids": ["a1"]})
        for st in _states(alice, bob, carol):
            assert st["last_action"]["cards"] == [wire_card("a1")]
            assert st["table"]["count"] == 1


def test_client_supplied_player_id_is_ignored() -> None:
    with _started_game() as (alice, bob, carol):
        # Bob forges Alice's id while it is Alice's turn: the server binds the
        # authenticated id (player-2), so this must be OUT_OF_TURN for Bob.
        bob.send(
            MessageType.ACTION,
            {
                "action_type": "play",
                "payload": {"card_ids": ["a1"]},
                "player_id": "player-1",
            },
        )
        err = _next_message(bob)
        assert err.type is MessageType.ERROR
        assert err.payload["code"] == "OUT_OF_TURN"

        alice.send_action("play", {"card_ids": ["a1"]})
        for st in _states(alice, bob, carol):
            assert st["last_action"]["player_id"] == "player-1"


def test_all_clients_receive_identical_last_action() -> None:
    with _started_game() as (alice, bob, carol):
        alice.send_action("play", {"card_ids": ["a1", "a2"]})
        states = _states(alice, bob, carol)
        expected = {
            "player_id": "player-1",
            "username": "Alice",
            "action_type": "play",
            "cards": [wire_card("a1"), wire_card("a2")],
            "summary": "played",
            "details": {},
        }
        for st in states:
            assert st["last_action"] == expected

        bob.send_action("pass")
        states = _states(alice, bob, carol)
        expected_pass = {
            "player_id": "player-2",
            "username": "Bob",
            "action_type": "pass",
            "cards": [],
            "summary": "passed",
            "details": {},
        }
        for st in states:
            assert st["last_action"] == expected_pass


def test_table_clears_when_every_other_player_has_tags() -> None:
    with _started_game() as (alice, bob, carol):
        alice.send_action("play", {"card_ids": ["a1"]})
        _states(alice, bob, carol)

        bob.send_action("pass")
        for st in _states(alice, bob, carol):
            assert not any(_tags(st).values())

        # Carol passes too: only Alice remains and the table clears.
        carol.send_action("pass")
        for st in _states(alice, bob, carol):
            assert not any(_tags(st).values())
            assert st["table"]["count"] == 0
            assert st["active_player_id"] == "player-1"
            assert st["last_action"]["action_type"] == "pass"
            assert st["last_action"]["player_id"] == "player-3"

        # Alice may now lead on the cleared table.
        alice.send_action("play", {"card_ids": ["a2"]})
        for st in _states(alice, bob, carol):
            assert st["last_action"]["action_type"] == "play"
            assert not any(_tags(st).values())

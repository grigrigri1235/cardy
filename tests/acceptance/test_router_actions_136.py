"""#136: generic router, client ``send_action`` and ``game_name`` in the lobby."""

from __future__ import annotations

import json
import socket
import threading
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import (
    EngineError,
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
)
from cardy.engine.adapter import make_engine
from cardy.networking import CardyClient, LobbyManager
from cardy.networking.client import ClientValidationError
from tests.acceptance.t4_harness import (
    RawPlayer,
    ScriptedEngine,
    session,
    start,
    thawed,
)


@pytest.mark.parametrize(
    "action_type,payload",
    [
        ("foo", {"x": [1, {"y": 2}]}),
        ("choose", {"choice_id": "colour", "value": "red"}),
        ("play", {"card_ids": ["a", "b"], "colour": "red", "n": 3, "flag": False}),
        ("pass", {"note": "kept"}),
        ("draw", {}),
    ],
)
def test_router_forwards_any_action_with_its_whole_payload(action_type: str, payload: dict) -> None:
    engine = ScriptedEngine()
    with session(engine) as players:
        start(players)
        players[0].action(action_type, payload)
        for player in players:
            player.expect("STATE_UPDATE")
    (action,) = engine.actions
    assert (action.player_id, action.action_type) == ("player-1", action_type)
    assert thawed(action.payload) == payload


@pytest.mark.parametrize("body", [{"action_type": "foo"}, {"action_type": "foo", "payload": None}])
def test_missing_or_null_payload_reaches_engine_as_empty_object(body: dict) -> None:
    engine = ScriptedEngine()
    with session(engine) as players:
        start(players)
        players[0].send("ACTION", body)
        players[0].expect("STATE_UPDATE")
    assert thawed(engine.actions[0].payload) == {}


def test_client_sent_player_id_is_never_used_as_identity() -> None:
    engine = ScriptedEngine()
    with session(engine) as players:
        start(players)
        players[1].send(
            "ACTION",
            {"action_type": "foo", "player_id": "player-1", "payload": {"player_id": "player-1"}},
        )
        players[1].expect("STATE_UPDATE")
    (action,) = engine.actions
    assert action.player_id == "player-2"
    assert thawed(action.payload) == {"player_id": "player-1"}


BAD_BODIES = {
    "no action_type": {"payload": {}},
    "empty body": {},
    "null action_type": {"action_type": None},
    "empty action_type": {"action_type": ""},
    "blank action_type": {"action_type": "  \t"},
    "number action_type": {"action_type": 5},
    "bool action_type": {"action_type": True},
    "list action_type": {"action_type": ["play"]},
    "object action_type": {"action_type": {"a": 1}},
    "list payload": {"action_type": "foo", "payload": [1]},
    "empty list payload": {"action_type": "foo", "payload": []},
    "string payload": {"action_type": "foo", "payload": "x"},
    "number payload": {"action_type": "foo", "payload": 7},
    "bool payload": {"action_type": "foo", "payload": False},
}


@pytest.mark.parametrize("body", BAD_BODIES.values(), ids=BAD_BODIES.keys())
def test_malformed_action_gets_invalid_action_and_connection_stays_open(body: dict) -> None:
    engine = ScriptedEngine()
    with session(engine) as players:
        start(players)
        players[0].send("ACTION", body)
        error = players[0].expect("ERROR")
        assert set(error) == {"code", "message"}
        assert error["code"] == "INVALID_ACTION"
        assert engine.actions == [], "a malformed ACTION must not reach the engine"
        players[0].action("pass")
        for player in players:  # the next message proves no one else got the error
            player.expect("STATE_UPDATE")


def test_action_before_join_gets_handshake_required() -> None:
    engine = ScriptedEngine()
    with session(engine) as players:
        stranger = RawPlayer(players[0].sock.getpeername()[1])
        try:
            stranger.action("foo")
            assert stranger.expect("ERROR")["code"] == "HANDSHAKE_REQUIRED"
        finally:
            stranger.close()
    assert engine.actions == []


def test_action_before_game_start_gets_invalid_action() -> None:
    engine = ScriptedEngine()
    with session(engine) as players:
        players[0].action("foo")
        assert players[0].expect("ERROR")["code"] == "INVALID_ACTION"
    assert engine.actions == []


@pytest.mark.parametrize(
    "error,code",
    [
        (OutOfTurnError("not your turn"), "OUT_OF_TURN"),
        (InvalidCardError("bad card"), "INVALID_CARD"),
        (InvalidActionError("unknown action"), "INVALID_ACTION"),
        (EngineError("rule failed", code="RULE_ERROR"), "RULE_ERROR"),
        (TypeError("odd"), "INVALID_ACTION"),
        (ValueError("odd"), "INVALID_ACTION"),
        (KeyError("odd"), "INVALID_ACTION"),
    ],
    ids=lambda value: value if isinstance(value, str) else type(value).__name__,
)
def test_engine_refusal_reaches_only_the_sender_with_its_code(error: Exception, code: str) -> None:
    engine = ScriptedEngine(outcomes=(error,))
    with session(engine) as players:
        start(players)
        players[1].action("foo", {"odd": [None]})
        reply = players[1].expect("ERROR")
        assert set(reply) == {"code", "message"}
        assert reply["code"] == code, f"the router must pass on the engine's refusal as {code}"
        assert len(engine.actions) == 1, "the engine, not the router, decides on the action"
        players[1].action("pass")
        for player in players:
            player.expect("STATE_UPDATE")


def _real_engine() -> Any:
    return make_engine(
        GameConfig(
            deck_size=12, initial_hand_size=3, min_players=2, max_players=4, shuffle_seed=7
        )
    )


@pytest.mark.parametrize(
    "card_ids",
    ["not-a-list", [], ["dup", "dup"], ["not-held"], [5], None],
    ids=["string", "empty", "repeated", "not held", "number", "missing"],
)
def test_real_engine_refuses_bad_card_ids_as_invalid_card(card_ids: Any) -> None:
    engine = _real_engine()
    with session(engine) as players:
        start(players)
        held = engine.get_state().players[0].hand.cards[0].card_id
        if card_ids == ["dup", "dup"]:
            card_ids = [held, held]
        players[0].action("play", {} if card_ids is None else {"card_ids": card_ids})
        assert players[0].expect("ERROR")["code"] == "INVALID_CARD"


def test_real_engine_unknown_action_and_wrong_turn_codes() -> None:
    engine = _real_engine()
    with session(engine) as players:
        start(players)
        players[0].action("no-such-action")
        assert players[0].expect("ERROR")["code"] == "INVALID_ACTION"
        card = engine.get_state().players[1].hand.cards[0].card_id
        players[1].action("play", {"card_ids": [card]})
        assert players[1].expect("ERROR")["code"] == "OUT_OF_TURN"


def test_lobby_payload_carries_game_name() -> None:
    lobby = LobbyManager(
        GameConfig(
            deck_size=4, initial_hand_size=1, min_players=2, max_players=3, game_name="my-game"
        )
    )
    payload = lobby.to_lobby_payload()
    assert set(payload) == {
        "phase", "host_id", "players", "min_players", "max_players", "game_name",
    }
    assert payload["game_name"] == "my-game"


def test_lobby_update_message_carries_game_name() -> None:
    with session(ScriptedEngine(), count=1, game_name="my-game") as players:
        last = json.loads(players[0].raw.splitlines()[-1])
    assert last["type"] == "LOBBY_UPDATE"
    assert last["payload"].get("game_name") == "my-game", "LOBBY_UPDATE needs game_name"


def _sent_by_client(send: Any) -> dict[str, Any]:
    """Run *send* on a connected client and return the frame the server side reads."""
    received: dict[str, Any] = {}
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(3.0)

        def serve() -> None:
            conn, _ = listener.accept()
            with conn, conn.makefile("rwb") as stream:
                conn.settimeout(3.0)
                stream.readline()
                welcome = {"player_id": "player-1", "username": "A", "is_host": True}
                stream.write((json.dumps({"type": "WELCOME", "payload": welcome}) + "\n").encode())
                stream.flush()
                received.update(json.loads(stream.readline()))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with CardyClient() as client:
            client.connect("127.0.0.1", listener.getsockname()[1], "A")
            send(client)
            thread.join(3.0)
    return received


@pytest.mark.parametrize(
    "send,expected",
    [
        (
            lambda c: c.send_action("foo", {"x": [1, {"y": 2}]}),
            {"action_type": "foo", "payload": {"x": [1, {"y": 2}]}},
        ),
        (lambda c: c.send_action("draw"), {"action_type": "draw", "payload": {}}),
        (
            lambda c: c.send_play(["a"]),
            {"action_type": "play", "payload": {"card_ids": ["a"]}},
        ),
        (lambda c: c.send_pass(), {"action_type": "pass", "payload": {}}),
    ],
    ids=["send_action", "send_action no payload", "send_play", "send_pass"],
)
def test_client_sends_exact_action_envelope(send: Any, expected: dict) -> None:
    assert _sent_by_client(send) == {"type": "ACTION", "payload": expected}


@pytest.mark.parametrize("args", [("",), ("  ",), (5,), (None,), ("foo", [1]), ("foo", "x")])
def test_client_send_action_rejects_bad_arguments(args: tuple) -> None:
    with pytest.raises(ClientValidationError):
        CardyClient().send_action(*args)

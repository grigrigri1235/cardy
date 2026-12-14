"""Unit tests for player-specific GameState and EngineResult serializer (Issue #22)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest

from cardy.contracts.engine import EngineResult, GamePhase, PlayCardAction
from cardy.contracts.errors import PlayerNotFoundError
from cardy.networking.serializer import (
    serialize_card,
    serialize_game_over,
    serialize_state_for_player,
    serialize_state_per_player,
)
from tests.doubles.fake_engine import (
    FakeCard,
    FakeGameEngine,
    FakeGameState,
    FakeHand,
    FakePlayer,
    FakeTable,
)


@dataclass(frozen=True)
class _BareCard:
    card_id: str


@dataclass(frozen=True)
class _MetadataCard:
    card_id: str
    suit: str
    rank: str

    def to_dict(self) -> dict[str, Any]:
        return {"card_id": self.card_id, "suit": self.suit, "rank": self.rank}


@dataclass(frozen=True)
class _InvalidToDictCard:
    card_id: str
    to_dict: str = "not_callable"


@dataclass(frozen=True)
class _IncompleteToDictCard:
    card_id: str

    def to_dict(self) -> dict[str, Any]:
        return {"suit": "spades"}


@dataclass(frozen=True)
class _NonJsonToDictCard:
    card_id: str

    def to_dict(self) -> dict[str, Any]:
        return {"card_id": self.card_id, "bad": {1, 2, 3}}


def test_serialize_card_variants() -> None:
    assert serialize_card(FakeCard("c-1")) == {"card_id": "c-1"}
    assert serialize_card(_MetadataCard("c-2", "hearts", "A")) == {
        "card_id": "c-2",
        "suit": "hearts",
        "rank": "A",
    }
    assert serialize_card(_BareCard("c-3")) == {"card_id": "c-3"}
    assert serialize_card(_InvalidToDictCard("c-4")) == {"card_id": "c-4"}
    assert serialize_card(_IncompleteToDictCard("c-5")) == {"card_id": "c-5"}

    with pytest.raises(TypeError):
        serialize_card(_NonJsonToDictCard("c-6"))


def test_serialize_state_for_player_isolates_hands_and_counts_on_empty_table() -> None:
    engine = FakeGameEngine(
        hands={
            "p1": ["alice-secret-1", "alice-secret-2", "alice-secret-3"],
            "p2": ["bob-secret-1", "bob-secret-2"],
        }
    )
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    p1_payload = serialize_state_for_player(state, "p1")
    p2_payload = serialize_state_for_player(state, "p2")

    assert p1_payload["phase"] == "PLAYING"
    assert p1_payload["active_player_id"] == "p1"
    assert p1_payload["winner_id"] is None
    assert p1_payload["you"] == {
        "player_id": "p1",
        "username": "Alice",
        "hand": [
            {"card_id": "alice-secret-1"},
            {"card_id": "alice-secret-2"},
            {"card_id": "alice-secret-3"},
        ],
    }
    assert p1_payload["players"] == [
        {
            "player_id": "p1",
            "username": "Alice",
            "card_count": 3,
            "is_active": True,
            "has_passed": False,
        },
        {
            "player_id": "p2",
            "username": "Bob",
            "card_count": 2,
            "is_active": False,
            "has_passed": False,
        },
    ]
    assert p1_payload["table"] == {"cards": [], "top_card": None, "count": 0}

    p1_json = json.dumps(p1_payload)
    assert json.loads(p1_json) == p1_payload
    for secret in ("bob-secret-1", "bob-secret-2"):
        assert secret not in p1_json
    for player_entry in p1_payload["players"]:
        assert "hand" not in player_entry

    assert p2_payload["you"] == {
        "player_id": "p2",
        "username": "Bob",
        "hand": [
            {"card_id": "bob-secret-1"},
            {"card_id": "bob-secret-2"},
        ],
    }
    assert p2_payload["players"] == [
        {
            "player_id": "p1",
            "username": "Alice",
            "card_count": 3,
            "is_active": True,
            "has_passed": False,
        },
        {
            "player_id": "p2",
            "username": "Bob",
            "card_count": 2,
            "is_active": False,
            "has_passed": False,
        },
    ]
    p2_json = json.dumps(p2_payload)
    assert json.loads(p2_json) == p2_payload
    for secret in ("alice-secret-1", "alice-secret-2", "alice-secret-3"):
        assert secret not in p2_json
    for player_entry in p2_payload["players"]:
        assert "hand" not in player_entry


def test_serialize_state_after_plays_updates_table_counts_and_active_player() -> None:
    engine = FakeGameEngine(
        hands={
            "p1": ["a1", "a2"],
            "p2": ["b1", "b2"],
            "p3": ["c1", "c2"],
        }
    )
    engine.start_game([("p1", "Alice"), ("p2", "Bob"), ("p3", "Carol")])
    engine.handle_action(PlayCardAction(player_id="p1", card_id="a1"))
    res = engine.handle_action(PlayCardAction(player_id="p2", card_id="b2"))

    payload_for_p3 = serialize_state_for_player(res.state, "p3")

    assert payload_for_p3["active_player_id"] == "p3"
    assert payload_for_p3["winner_id"] is None
    assert payload_for_p3["table"] == {
        "cards": [{"card_id": "a1"}, {"card_id": "b2"}],
        "top_card": {"card_id": "b2"},
        "count": 2,
    }
    assert payload_for_p3["players"] == [
        {"player_id": "p1", "username": "Alice", "card_count": 1, "is_active": False, "has_passed": False},
        {"player_id": "p2", "username": "Bob", "card_count": 1, "is_active": False, "has_passed": False},
        {"player_id": "p3", "username": "Carol", "card_count": 2, "is_active": True, "has_passed": False},
    ]
    assert payload_for_p3["you"]["hand"] == [{"card_id": "c1"}, {"card_id": "c2"}]
    assert json.loads(json.dumps(payload_for_p3)) == payload_for_p3


def test_serialize_state_for_player_finished_state_includes_winner_id() -> None:
    engine = FakeGameEngine(hands={"p1": ["last-card"], "p2": ["b1", "b2"]})
    engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    result = engine.handle_action(PlayCardAction(player_id="p1", card_id="last-card"))

    p2_payload = serialize_state_for_player(result.state, "p2")
    assert p2_payload["phase"] == "FINISHED"
    assert p2_payload["active_player_id"] is None
    assert p2_payload["winner_id"] == "p1"
    assert p2_payload["you"]["hand"] == [{"card_id": "b1"}, {"card_id": "b2"}]
    assert p2_payload["table"] == {
        "cards": [{"card_id": "last-card"}],
        "top_card": {"card_id": "last-card"},
        "count": 1,
    }


def test_serialize_state_for_unknown_player_raises_player_not_found() -> None:
    engine = FakeGameEngine(hands={"p1": ["a1"], "p2": ["b1"]})
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    with pytest.raises(PlayerNotFoundError, match="p999"):
        serialize_state_for_player(state, "p999")

    empty_state = FakeGameState(
        phase=GamePhase.LOBBY,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id=None,
    )
    with pytest.raises(PlayerNotFoundError):
        serialize_state_for_player(empty_state, "p1")


def test_serialize_state_per_player_returns_mapping_for_all_players() -> None:
    engine = FakeGameEngine(hands={"p1": ["a1"], "p2": ["b1", "b2"]})
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    all_payloads = serialize_state_per_player(state)
    assert set(all_payloads.keys()) == {"p1", "p2"}
    assert all_payloads["p1"]["you"]["hand"] == [{"card_id": "a1"}]
    assert all_payloads["p2"]["you"]["hand"] == [{"card_id": "b1"}, {"card_id": "b2"}]
    assert all_payloads["p1"]["players"] == all_payloads["p2"]["players"]
    assert all_payloads["p1"]["table"] == all_payloads["p2"]["table"]

    empty_state = FakeGameState(
        phase=GamePhase.LOBBY,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id=None,
    )
    assert serialize_state_per_player(empty_state) == {}


def test_serialize_game_over_resolves_winner_username_and_json_roundtrip() -> None:
    engine = FakeGameEngine(hands={"p1": ["winning-card"], "p2": ["b1", "b2"]})
    engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    result = engine.handle_action(PlayCardAction(player_id="p1", card_id="winning-card"))

    payload = serialize_game_over(result)
    assert payload == {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "p1",
        "winner_username": "Alice",
    }
    assert json.loads(json.dumps(payload)) == payload


def test_serialize_game_over_handles_none_winner_and_explicit_state_override() -> None:
    post_state = FakeGameState(
        phase=GamePhase.FINISHED,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id=None,
    )
    draw_result = EngineResult(
        state=post_state,
        game_over=True,
        winner_id=None,
        reason="insufficient_players",
    )
    assert serialize_game_over(draw_result) == {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": None,
        "winner_username": None,
    }

    prior_state = FakeGameState(
        phase=GamePhase.PLAYING,
        players=(
            FakePlayer(player_id="p2", username="Bob", hand=FakeHand([FakeCard("b1")])),
        ),
        table=FakeTable(),
        active_player_id="p2",
        winner_id=None,
    )
    forfeit_result = EngineResult(
        state=post_state,
        game_over=True,
        winner_id="p2",
        reason="opponent_disconnected",
    )
    assert serialize_game_over(forfeit_result, state=prior_state) == {
        "phase": "FINISHED",
        "reason": "opponent_disconnected",
        "winner_id": "p2",
        "winner_username": "Bob",
    }

    unknown_winner_result = EngineResult(
        state=post_state,
        game_over=True,
        winner_id="p-missing",
        reason="forfeit",
    )
    assert serialize_game_over(unknown_winner_result) == {
        "phase": "FINISHED",
        "reason": "forfeit",
        "winner_id": "p-missing",
        "winner_username": None,
    }

"""Unit tests for GameAction, LastAction and freezing contracts."""

from __future__ import annotations

import dataclasses
from types import MappingProxyType

import pytest

import cardy.contracts as contracts
import cardy.protocol as protocol
from cardy.contracts.engine import (
    GameAction,
    GameStateProtocol,
    LastAction,
)
from cardy.engine.setup import create_game
from tests.doubles.fake_engine import FakeGameEngine


def test_game_action_is_frozen_with_fields() -> None:
    action = GameAction("p1", "play", {"card_ids": ["card-001"]})
    assert action.player_id == "p1"
    assert action.action_type == "play"
    assert action.payload == {"card_ids": ("card-001",)}
    with pytest.raises(dataclasses.FrozenInstanceError):
        action.player_id = "p2"  # type: ignore[misc]


def test_game_action_payload_is_deep_frozen_copy() -> None:
    ids = ["a", "b"]
    raw = {"card_ids": ids, "meta": {"k": [1, 2]}}
    action = GameAction("p1", "play", raw)
    raw["card_ids"] = []
    ids.append("c")
    assert action.payload["card_ids"] == ("a", "b")
    assert isinstance(action.payload, MappingProxyType)
    assert isinstance(action.payload["meta"], MappingProxyType)
    assert action.payload["meta"]["k"] == (1, 2)
    with pytest.raises(TypeError):
        action.payload["x"] = 1  # type: ignore[index]
    with pytest.raises(TypeError):
        action.payload["meta"]["k"] = 1  # type: ignore[index]


def test_game_action_pass_has_empty_payload() -> None:
    assert GameAction("p1", "pass", {}).payload == {}


def test_last_action_is_frozen_and_cards_default_empty() -> None:
    last = LastAction("p1", "Ann", "pass")
    assert last.cards == ()
    assert (last.player_id, last.username, last.action_type) == ("p1", "Ann", "pass")
    with pytest.raises(dataclasses.FrozenInstanceError):
        last.username = "Bob"  # type: ignore[misc]


def test_new_names_exported() -> None:
    for name in (
        "GameAction",
        "LastAction",
    ):
        assert name in contracts.__all__
        assert hasattr(contracts, name)
    for name in ("STATE_FIELD_LAST_ACTION",):
        assert name in protocol.__all__
        assert hasattr(protocol, name)


def test_fake_engine_state_still_satisfies_state_protocol() -> None:
    engine = FakeGameEngine()
    state = engine.start_game([("p1", "Ann"), ("p2", "Bob")])
    assert isinstance(state, GameStateProtocol)


def test_real_game_state_still_satisfies_state_protocol() -> None:
    from cardy.contracts.config import GameConfig

    state = create_game(
        GameConfig(deck_size=12, initial_hand_size=3, min_players=2, max_players=4)
    )
    assert isinstance(state, GameStateProtocol)


def test_freeze_custom_state_is_read_only_deep_copy() -> None:
    raw = {"ids": ["p2"], "nested": {"a": [1]}}
    frozen = contracts.freeze_custom_state(raw)
    raw["ids"].append("p3")
    assert frozen["ids"] == ("p2",)
    assert frozen["nested"]["a"] == (1,)
    assert isinstance(frozen["nested"], MappingProxyType)
    with pytest.raises(TypeError):
        frozen["x"] = 1  # type: ignore[index]
    assert "freeze_custom_state" in contracts.__all__


def test_freeze_sets_and_gameaction_payload() -> None:
    raw = {"passed": {"p1"}, "nested": [{"s": {1, 2}}]}
    frozen = contracts.freeze_custom_state(raw)
    raw["passed"].add("p2")
    assert frozen["passed"] == frozenset({"p1"})
    assert isinstance(frozen["nested"][0]["s"], frozenset)
    action = GameAction("p1", "play", {"card_ids": {"c1"}})
    assert isinstance(action.payload["card_ids"], frozenset)


def test_freeze_rejects_unhashable_mutable_values() -> None:
    with pytest.raises(TypeError, match="bytearray"):
        contracts.freeze_custom_state({"b": bytearray(b"x")})
    with pytest.raises(TypeError):
        contracts.freeze_custom_state({"s": {1}, "o": [bytearray()]})

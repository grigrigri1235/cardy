"""Shared contract types and message names (#128)."""

from __future__ import annotations

import copy
import dataclasses
import pickle

import pytest

from cardy import contracts, protocol
from cardy.contracts import (
    AvailableAction,
    CardProtocol,
    ChoiceOption,
    GameConfig,
    GameStateProtocol,
    LastAction,
    PendingChoice,
    PlayerProtocol,
)
from cardy.engine.model import Card, Player, make_state
from tests.doubles.fake_engine import FakeGameEngine

PUBLIC_STATE = {"draw_pile_count": None, "turn_direction": 1, "fields": ()}
SCHEMA = {"n": {"type": "option", "options": [{"value": "a", "label": "A"}]}}


def _fake_state():
    return FakeGameEngine().start_game([("p1", "Ann"), ("p2", "Bob")])


def test_available_action_defaults_and_frozen() -> None:
    action = AvailableAction("go", "Go")
    assert action.playable_card_ids == ()
    assert (action.min_cards, action.max_cards) == (0, 0)
    assert dict(action.params_schema) == {}
    assert (action.kind, action.style) == ("simple", "secondary")
    with pytest.raises(dataclasses.FrozenInstanceError):
        action.label = "x"  # type: ignore[misc]


def test_available_action_freezes_containers() -> None:
    ids = ["c1"]
    action = AvailableAction("go", "Go", ids, 1, 1, SCHEMA)
    ids.append("c2")
    assert action.playable_card_ids == ("c1",)
    with pytest.raises(TypeError):
        action.params_schema["n"]["type"] = "x"  # type: ignore[index]
    hash(action)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"action_type": ""},
        {"label": ""},
        {"min_cards": -1},
        {"max_cards": -1},
        {"min_cards": 2, "max_cards": 1},
    ],
)
def test_available_action_rejects(kwargs) -> None:
    with pytest.raises(ValueError):
        AvailableAction(**{"action_type": "go", "label": "Go", **kwargs})


def test_choice_types() -> None:
    assert ChoiceOption("a", "A").accent_hex is None
    for value, label in (("", "A"), ("a", "")):
        with pytest.raises(ValueError):
            ChoiceOption(value, label)
    assert PendingChoice("c", "p1", "Pick").options == ()
    assert PendingChoice("c", "p1", "Pick", [ChoiceOption("a", "A")]).options == (
        ChoiceOption("a", "A"),
    )
    assert contracts.ACTION_CHOOSE == "choose"


def test_last_action_new_fields() -> None:
    plain = LastAction("p1", "Ann", "go")
    assert (plain.cards, plain.summary, dict(plain.details)) == ((), "", {})
    action = LastAction("p1", "Ann", "go", [Card("c1")], "did", {"k": [1]})
    assert action.cards == (Card("c1"),)
    assert action.details["k"] == (1,)
    with pytest.raises(TypeError):
        action.details["x"] = 1  # type: ignore[index]
    hash(action)


@pytest.mark.parametrize("clone", [copy.deepcopy, lambda v: pickle.loads(pickle.dumps(v))])
def test_values_survive_copy_and_pickle(clone) -> None:
    action = AvailableAction("go", "Go", ("c1",), 1, 1, SCHEMA)
    last = LastAction("p1", "Ann", "go", (Card("c1"),), "did", {"k": {"n": [1]}})
    assert clone(action) == action
    assert clone(last) == last
    state = dataclasses.replace(
        make_state(), available_actions=(action,), last_action=last
    )
    assert clone(state) == state


# The fake publishes play and pass for its active player (requirements 4.3).
def _fake_actions():
    return (
        AvailableAction(
            "play", "Play Card", ("c-0-0", "c-0-1", "c-0-2"), 1, 3,
            kind="card_selection", style="primary",
        ),
        AvailableAction("pass", "Pass"),
    )


@pytest.mark.parametrize(
    "build_state,build_actions",
    [(make_state, tuple), (_fake_state, _fake_actions)],
    ids=["real", "fake"],
)
def test_state_defaults_satisfy_protocols(build_state, build_actions) -> None:
    state, actions = build_state(), build_actions()
    assert isinstance(state, GameStateProtocol)
    assert dict(state.public_state) == PUBLIC_STATE
    with pytest.raises(TypeError):
        state.public_state["turn_direction"] = -1  # type: ignore[index]
    assert state.available_actions == actions
    assert state.pending_choice is None
    assert state.card_display is None
    assert state.game_name == "cardy"
    player = state.players[0]
    assert isinstance(player, PlayerProtocol)
    assert player.tags == ()
    assert isinstance(player.hand.cards[0], CardProtocol)


def test_game_name_comes_from_config() -> None:
    config = GameConfig(4, 1, 2, 2, game_name="other")
    assert make_state(config=config).game_name == "other"


def test_player_tags_list_becomes_tuple() -> None:
    assert Player("p1", "Ann", tags=["a"]).tags == ("a",)  # type: ignore[arg-type]


def test_wire_constants_and_exports() -> None:
    expected = {
        "STATE_FIELD_LAST_ACTION": "last_action",
        "STATE_FIELD_PUBLIC_STATE": "public_state",
        "STATE_FIELD_PENDING_CHOICE": "pending_choice",
        "STATE_FIELD_ZONES": "zones",
        "PLAYER_FIELD_TAGS": "tags",
        "YOU_FIELD_AVAILABLE_ACTIONS": "available_actions",
    }
    for name, value in expected.items():
        assert getattr(protocol, name) == value
        assert name in protocol.__all__
        assert name in protocol.messages.__all__
    for name in ("ACTION_CHOOSE", "AvailableAction", "ChoiceOption", "PendingChoice"):
        assert name in contracts.__all__

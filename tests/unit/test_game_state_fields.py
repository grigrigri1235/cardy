"""GameState.custom_state / last_action fields and their helpers (#67)."""

from __future__ import annotations

import copy
import pickle
from dataclasses import FrozenInstanceError, replace

import pytest

from cardy.contracts import (
    CUSTOM_STATE_PASSED_PLAYERS,
    AvailableAction,
    ChoiceOption,
    GameStateProtocol,
    LastAction,
    PendingChoice,
)
from cardy.engine.model import (
    Card,
    GameState,
    Table,
    clear_table,
    make_state,
    with_custom_state,
)


def test_defaults_are_empty_and_none() -> None:
    state = make_state()
    assert dict(state.custom_state) == {}
    assert state.last_action is None


def test_custom_state_is_read_only() -> None:
    state = make_state(custom_state={"a": [1, 2], "nested": {"x": 1}})
    with pytest.raises(TypeError):
        state.custom_state["a"] = 3  # type: ignore[index]
    with pytest.raises(TypeError):
        state.custom_state["nested"]["x"] = 2  # type: ignore[index]
    assert state.custom_state["a"] == (1, 2)


def test_custom_state_copied_from_caller_dict() -> None:
    source = {"k": "v"}
    state = make_state(custom_state=source)
    source["k"] = "changed"
    assert state.custom_state["k"] == "v"


def test_game_state_stays_frozen() -> None:
    state = make_state()
    with pytest.raises(FrozenInstanceError):
        state.custom_state = {}  # type: ignore[misc]


def test_hash_and_protocol_still_work() -> None:
    action = LastAction("player-1", "Alice", "play", (Card("card-001"),))
    state = make_state(custom_state={"k": ["v"]}, last_action=action)
    assert isinstance(hash(state), int)
    assert isinstance(state, GameStateProtocol)
    assert state == replace(state)


def test_with_custom_state_merges_and_freezes() -> None:
    state = make_state(custom_state={"keep": 1, "swap": 1})
    new = with_custom_state(state, {"swap": 2, CUSTOM_STATE_PASSED_PLAYERS: ["player-2"]})
    assert dict(new.custom_state) == {
        "keep": 1,
        "swap": 2,
        CUSTOM_STATE_PASSED_PLAYERS: ("player-2",),
    }
    assert dict(state.custom_state) == {"keep": 1, "swap": 1}
    with pytest.raises(TypeError):
        new.custom_state["keep"] = 0  # type: ignore[index]


def test_with_custom_state_returns_game_state_with_other_fields_intact() -> None:
    state = make_state(table=["card-001"])
    new = with_custom_state(state, {"a": 1})
    assert isinstance(new, GameState)
    assert new.table == state.table
    assert new.players == state.players


def test_clear_table_empties_pile_only() -> None:
    state = make_state(table=["card-001", "card-002"], custom_state={"a": 1})
    cleared = clear_table(state)
    assert cleared.table == Table()
    assert len(state.table.cards) == 2
    assert cleared.players == state.players
    assert dict(cleared.custom_state) == {"a": 1}


def test_last_action_recorded_fields() -> None:
    action = LastAction("player-1", "Alice", "pass")
    state = make_state(last_action=action)
    assert state.last_action is not None
    assert (state.last_action.player_id, state.last_action.username) == ("player-1", "Alice")
    assert state.last_action.action_type == "pass"
    assert state.last_action.cards == ()


def _rich_state() -> GameState:
    state = make_state(
        custom_state={
            CUSTOM_STATE_PASSED_PLAYERS: ["player-2"],
            "nested": {"a": [1, {"b": 2}]},
            "last_play_player_id": None,
        },
        last_action=LastAction("player-1", "Alice", "play", (Card("card-001"),)),
    )
    return state


def test_game_state_deepcopy_and_pickle_round_trip() -> None:
    state = _rich_state()
    for clone in (copy.deepcopy(state), pickle.loads(pickle.dumps(state))):
        assert clone == state
        assert hash(clone) == hash(state)
        assert clone.last_action == state.last_action
        assert clone.custom_state[CUSTOM_STATE_PASSED_PLAYERS] == ("player-2",)
        assert clone.custom_state["nested"]["a"][1]["b"] == 2
        with pytest.raises(TypeError):
            clone.custom_state["x"] = 1  # type: ignore[index]


def test_game_state_without_custom_state_round_trips() -> None:
    state = make_state()
    clone = pickle.loads(pickle.dumps(state))
    assert clone == state
    assert dict(clone.custom_state) == {}


def test_vars_and_turn_direction_defaults() -> None:
    state = make_state()
    assert dict(state.vars) == {}
    assert state.turn_direction == 1


def test_vars_are_a_read_only_copy() -> None:
    source = {"active": "a", "count": 1}
    state = make_state(vars=source, turn_direction=-1)
    source["count"] = 2
    assert dict(state.vars) == {"active": "a", "count": 1}
    assert state.turn_direction == -1
    with pytest.raises(TypeError):
        state.vars["count"] = 3  # type: ignore[index]
    assert hash(state) == hash(make_state(turn_direction=-1))


def test_make_state_passes_public_view_and_choice_fields() -> None:
    choice = PendingChoice("pick", "player-1", "Pick one", (ChoiceOption("a", "A"),))
    actions = (AvailableAction("go", "Go"),)
    public = {"draw_pile_count": 3, "turn_direction": -1, "fields": {"x": "y"}}
    state = make_state(pending_choice=choice, available_actions=actions, public_state=public)
    assert state.pending_choice == choice
    assert state.available_actions == actions
    assert state.public_state["fields"]["x"] == "y"
    assert make_state().public_state == make_state(public_state=None).public_state


@pytest.mark.parametrize("clone", [copy.deepcopy, lambda v: pickle.loads(pickle.dumps(v))])
def test_new_state_fields_survive_copy_and_pickle(clone) -> None:
    state = make_state(
        vars={"active": None, "count": 2},
        turn_direction=-1,
        pending_choice=PendingChoice("pick", "player-1", "Pick one"),
    )
    copied = clone(state)
    assert copied == state
    with pytest.raises(TypeError):
        copied.vars["count"] = 3  # type: ignore[index]

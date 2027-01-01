"""#133: turn order, the turn counter and the end of the game."""

from __future__ import annotations

from dataclasses import replace

import pytest

from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import InvalidActionError
from cardy.engine import adapter as engine_adapter
from cardy.engine import rules as engine_rules
from cardy.engine.model import with_hand

from tests.acceptance.engine_pipeline_support import (
    NAMES,
    act,
    hand_of,
    make_config,
    new_game,
    with_choice,
)


def _tagged(state, *player_ids):
    return replace(
        state,
        players=tuple(
            replace(p, tags=("out",)) if p.player_id in player_ids else p
            for p in state.players
        ),
    )


@pytest.mark.parametrize(
    "direction,tagged,action,payload,expected",
    [
        (1, (), "step", {}, "p2"),
        (-1, (), "step", {}, "p4"),
        (1, (), "leap", {"count": 2}, "p3"),
        (-1, (), "leap", {"count": 3}, "p2"),
        (1, (), "leap", {"count": 4}, "p1"),
        (1, ("p2",), "step", {}, "p3"),
        (-1, ("p4", "p3"), "step", {}, "p2"),
        (1, ("p2",), "leap", {"count": 2}, "p4"),
        (1, ("p2", "p3", "p4"), "step", {}, "p1"),
        (1, ("p1", "p2", "p3", "p4"), "step", {}, "p2"),
        (1, (), "again", {}, "p1"),
        (1, ("p3",), "jump", {"to": "p3"}, "p3"),
    ],
)
def test_turn_plan_picks_the_next_player(direction, tagged, action, payload, expected):
    state, interpreter = new_game(4)
    state = replace(_tagged(state, *tagged), turn_direction=direction)
    state = act(state, interpreter, action, **payload)
    assert state.active_player_id == expected
    assert state.turn_direction == direction
    assert state.public_state["turn_direction"] == direction


def test_a_tag_added_by_the_action_counts_for_its_own_turn_step():
    state, interpreter = new_game()
    state = act(state, interpreter, "mark", who="p2")
    assert state.active_player_id == "p3"


def test_the_turn_plan_starts_fresh_for_every_action():
    state, interpreter = new_game()
    state = act(state, interpreter, "again")
    state = act(state, interpreter, "step")
    assert state.active_player_id == "p2"


def test_turn_number_counts_only_actions_with_counts_as_turn():
    state, interpreter = new_game()
    state = act(state, interpreter, "step")
    assert state.turn_number == 1
    state = act(state, interpreter, "rest")
    assert (state.turn_number, state.active_player_id) == (1, "p3")
    state = act(state, interpreter, "again")
    assert state.turn_number == 2


def test_answering_a_choice_runs_its_effects_without_counting_a_turn():
    state, interpreter = new_game()
    state = with_choice(state, "p2")
    state = act(state, interpreter, "choose", choice_id="color", value="b")
    assert state.vars["picked"] == "b"
    assert state.pending_choice is None
    assert state.active_player_id == "p3", "advance 1 from the chooser"
    assert state.turn_number == 0
    assert state.last_action.summary == "Ben: Bee"
    assert state.available_actions


@pytest.mark.parametrize(
    "payload",
    [
        {"choice_id": "other", "value": "a"},
        {"choice_id": "color", "value": "z"},
        {"choice_id": "color"},
        {"value": "a"},
        {"choice_id": "color", "value": "a", "extra": 1},
    ],
)
def test_a_wrong_answer_is_rejected_and_the_choice_stays_open(payload):
    state, interpreter = new_game()
    state = with_choice(state, "p1")
    with pytest.raises(InvalidActionError):
        act(state, interpreter, "choose", **payload)
    assert state.pending_choice.choice_id == "color"
    assert state.vars["picked"] is None


def _assert_over(state, winner, reason):
    assert state.phase is GamePhase.FINISHED
    assert (state.winner_id, state.end_reason) == (winner, reason)
    assert state.active_player_id is None
    assert state.pending_choice is None
    assert state.available_actions == ()


def test_playing_the_last_card_wins_before_any_turn_plan():
    state, interpreter = new_game()
    state = with_hand(state, "p1", hand_of("p1", "circle"))
    state = act(state, interpreter, "win_and_jump", card_ids=["p1-1"], to="p3")
    _assert_over(state, "p1", "empty_hand")
    assert state.turn_number == 1, "the winning action is counted"
    assert state.public_state["fields"]["active"] is None, "public_state is refreshed"
    with pytest.raises(InvalidActionError):
        engine_rules.handle_action(state, GameAction("p3", "step", {}), interpreter)


def test_max_turns_ends_the_game_on_the_nth_counted_action():
    state, interpreter = new_game(max_turns=2)
    state = with_hand(state, "p3", hand_of("p3", "circle"))
    state = act(state, interpreter, "step")
    state = act(state, interpreter, "rest")
    assert state.phase is GamePhase.PLAYING
    state = act(state, interpreter, "step")
    assert state.turn_number == 2
    _assert_over(state, "p3", "max_turns")


def test_an_empty_hand_beats_max_turns():
    state, interpreter = new_game(max_turns=1)
    state = with_hand(state, "p1", hand_of("p1", "circle"))
    state = act(state, interpreter, "play", card_ids=["p1-1"])
    _assert_over(state, "p1", "empty_hand")


def test_check_end_clears_the_choice_and_the_available_actions():
    state, _ = new_game()
    offered = state.available_actions
    state = replace(with_choice(state, "p1"), available_actions=offered)
    state = engine_rules.check_end(with_hand(state, "p2", []))
    _assert_over(state, "p2", "empty_hand")


def test_adapter_reports_the_end_of_the_game():
    engine = engine_adapter.make_engine(make_config(max_turns=1))
    engine.start_game(NAMES[:2])
    result = engine.handle_action(GameAction("p1", "step", {}))
    assert result.game_over and result.reason == "max_turns"
    assert result.state is engine.get_state()

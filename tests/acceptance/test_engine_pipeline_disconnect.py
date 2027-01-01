"""#133: a player leaves (engine calls only, no network)."""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import PlayerNotFoundError
from cardy.engine import adapter as engine_adapter
from cardy.engine import rules as engine_rules

from tests.acceptance.engine_pipeline_support import (
    fields,
    NAMES,
    act,
    make_config,
    new_game,
    with_choice,
)

UNKNOWN_PLAYER = {"do": "add_player_tag", "player": "'nobody'", "tag": "out"}


def _ids(state):
    return [p.player_id for p in state.players]


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("players,seat", [(n, i) for n in (3, 4) for i in range(n)])
def test_active_player_leaves_and_the_turn_moves_along_the_direction(players, seat, direction):
    state, interpreter = new_game(players)
    leaver = NAMES[seat][0]
    state = replace(state, active_player_id=leaver, turn_direction=direction)
    left = [pid for pid, _ in NAMES[:players] if pid != leaver]
    expected = left[seat % len(left)] if direction == 1 else left[(seat - 1) % len(left)]
    after = engine_rules.remove_player(state, leaver, interpreter)
    assert _ids(after) == left
    assert after.active_player_id == expected
    assert after.turn_number == state.turn_number
    assert after.phase is GamePhase.PLAYING
    assert fields(after)["active"] == expected
    assert after.available_actions, "actions of the new active player"


def test_another_player_leaves_and_the_turn_stays():
    state, interpreter = new_game()
    state = act(state, interpreter, "step")  # p2 to act, p1 acted last
    after = engine_rules.remove_player(state, "p3", interpreter)
    assert after.active_player_id == "p2"
    assert after.turn_number == 1
    assert after.last_action.player_id == "p1"
    assert after.vars["gone"] == "p3", "on_player_removed ran"
    assert after.table == state.table and after.deck == state.deck, "their cards leave the game"


def test_last_action_of_the_leaver_is_cleared():
    state, interpreter = new_game()
    state = act(state, interpreter, "step")
    assert engine_rules.remove_player(state, "p1", interpreter).last_action is None


@pytest.mark.parametrize(
    "effect,expected",
    [
        ({"do": "set_turn", "player": "first(players_without_tag('x'))"}, "p1"),
        ({"do": "advance_turn"}, "p4"),
    ],
)
def test_trigger_can_move_the_turn_from_the_new_active_player(effect, expected):
    state, interpreter = new_game(4, trigger=[effect])
    state = replace(state, active_player_id="p2")
    after = engine_rules.remove_player(state, "p2", interpreter)  # seat rule gives p3
    assert after.active_player_id == expected


@pytest.mark.parametrize("direction,expected", [(1, "p3"), (-1, "p1")])
def test_chooser_leaves_choice_closes_on_cancel_runs_and_turn_moves(direction, expected):
    state, interpreter = new_game()
    state = replace(with_choice(state, "p2"), turn_direction=direction)
    after = engine_rules.remove_player(state, "p2", interpreter)
    assert after.pending_choice is None
    assert after.vars["picked"] == "cancelled"
    assert after.vars["cancelled_by"] == "p2"
    assert after.vars["active_at_cancel"] == expected, "the turn moves before on_cancel runs"
    assert after.vars["gone"] == "p2"
    assert after.active_player_id == expected
    assert after.available_actions


def test_another_player_leaves_while_a_choice_is_open():
    state, interpreter = new_game(
        trigger=[{"do": "set_turn", "player": "first(players_without_tag('x'))"}]
    )
    state = with_choice(state, "p2")
    after = engine_rules.remove_player(state, "p3", interpreter)
    assert after.pending_choice == state.pending_choice
    assert after.active_player_id == "p2", "set_turn is ignored while the choice is open"
    assert after.vars["picked"] is None, "on_cancel must not run"
    assert after.available_actions == ()
    done = act(after, interpreter, "choose", choice_id="color", value="a")
    assert done.vars["picked"] == "a"


@pytest.mark.parametrize("leaver", ["p1", "p2"])
def test_with_one_player_left_the_game_ends(leaver):
    state, interpreter = new_game(2)
    state = with_choice(state, "p1")
    after = engine_rules.remove_player(state, leaver, interpreter)
    assert after.phase is GamePhase.FINISHED
    assert after.end_reason == "insufficient_players"
    assert after.winner_id == ({"p1", "p2"} - {leaver}).pop()
    assert after.active_player_id is None
    assert after.pending_choice is None
    assert after.available_actions == ()
    assert after.vars["gone"] == leaver, "the trigger runs before check_end"


def test_a_failing_trigger_is_dropped_logged_and_the_removal_goes_on(caplog):
    trigger = [{"do": "set_var", "name": "gone", "value": "removed_player_id"}, UNKNOWN_PLAYER]
    state, interpreter = new_game(trigger=trigger)
    with caplog.at_level(logging.WARNING):
        after = engine_rules.remove_player(state, "p1", interpreter)
    assert _ids(after) == ["p2", "p3"] and after.active_player_id == "p2"
    assert after.vars["gone"] is None, "the failing list's changes are dropped"
    assert any(r.levelno >= logging.WARNING for r in caplog.records)


def test_a_failing_on_cancel_is_dropped_but_the_trigger_still_runs(caplog):
    on_cancel = [{"do": "set_var", "name": "picked", "value": "'x'"}, UNKNOWN_PLAYER]
    state, interpreter = new_game(on_cancel=on_cancel)
    state = with_choice(state, "p1")
    with caplog.at_level(logging.WARNING):
        after = engine_rules.remove_player(state, "p1", interpreter)
    assert after.pending_choice is None
    assert after.vars["picked"] is None
    assert after.vars["gone"] == "p1"
    assert after.active_player_id == "p2"
    assert any(r.levelno >= logging.WARNING for r in caplog.records)


def test_unknown_player_is_rejected():
    state, interpreter = new_game()
    with pytest.raises(PlayerNotFoundError):
        engine_rules.remove_player(state, "zz", interpreter)
    assert _ids(state) == ["p1", "p2", "p3"]


def test_after_the_game_ended_only_the_player_is_removed():
    state, interpreter = new_game(max_turns=1)
    state = act(state, interpreter, "step")
    after = engine_rules.remove_player(state, "p2", interpreter)
    assert _ids(after) == ["p1", "p3"]
    assert (after.phase, after.end_reason) == (state.phase, state.end_reason)
    assert after.vars["gone"] is None


def test_adapter_removes_a_player_through_the_rules():
    engine = engine_adapter.make_engine(make_config())
    engine.start_game(NAMES[:3])
    result = engine.remove_player("p1")
    assert not result.game_over
    assert result.reason == engine_adapter.REASON_PLAYER_DISCONNECTED
    assert result.state.active_player_id == "p2"
    assert result.state.vars["gone"] == "p1"

"""#133 pipeline steps that only #143/#144 primitives can reach.

These also need request_choice, reverse_direction, draw_cards and recycle_pile.
"""

from __future__ import annotations

import copy
import random
from dataclasses import replace

import pytest

from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import OutOfTurnError
from cardy.engine import adapter as engine_adapter
from cardy.engine.model import with_hand

from tests.acceptance.engine_pipeline_support import (
    NAMES,
    act,
    card,
    hand_of,
    make_config,
    new_game,
    with_table,
)


def test_a_requested_choice_holds_the_turn_and_counts_the_play_once():
    state, interpreter = new_game(wave2=True)
    state = act(state, interpreter, "ask", card_ids=["p1-1"])
    choice = state.pending_choice
    assert (choice.choice_id, choice.player_id, choice.prompt) == ("color", "p1", "Pick a color")
    assert [(o.value, o.label) for o in choice.options] == [("a", "a"), ("b", "Bee")]
    assert state.active_player_id == "p1"
    assert state.available_actions == ()
    assert state.turn_number == 1
    state = act(state, interpreter, "choose", choice_id="color", value="a")
    assert (state.active_player_id, state.turn_number) == ("p2", 1)


def test_the_chooser_becomes_active_and_the_first_plan_is_dropped():
    state, interpreter = new_game(wave2=True)
    state = act(state, interpreter, "ask_other", who="p3")  # also asks repeat_turn
    assert state.active_player_id == "p3"
    with pytest.raises(OutOfTurnError):
        act(state, interpreter, "choose", player_id="p1", choice_id="color", value="a")
    state = act(state, interpreter, "choose", choice_id="color", value="a")
    assert state.active_player_id == "p1", "advance 1 from the chooser p3"


def test_a_final_card_that_requests_a_choice_ends_the_game_with_no_choice():
    state, interpreter = new_game(wave2=True)
    state = with_hand(state, "p1", hand_of("p1", "circle"))
    state = act(state, interpreter, "ask", card_ids=["p1-1"])
    assert state.phase is GamePhase.FINISHED
    assert state.pending_choice is None and state.active_player_id is None


def test_the_turn_follows_the_direction_as_it_is_after_the_effects():
    state, interpreter = new_game(wave2=True)
    state = act(state, interpreter, "turn_back")
    assert (state.turn_direction, state.active_player_id) == (-1, "p3")
    assert state.public_state["turn_direction"] == -1


def _recyclable():
    state, interpreter = new_game(wave2=True)
    return with_table(state, *(card(f"t-{i}") for i in range(6))), interpreter


def test_the_rng_advances_only_when_the_whole_action_succeeds():
    from cardy.interpreter.errors import EffectError

    state, interpreter = _recyclable()
    assert isinstance(state.public_state["draw_pile_count"], int)
    rng = random.Random(5)
    untouched = rng.getstate()
    before = copy.deepcopy(state)
    with pytest.raises(EffectError):
        act(state, interpreter, "churn_fail", rng=rng)  # shuffles, then fails
    assert rng.getstate() == untouched
    assert state == before
    after = act(state, interpreter, "churn", rng=rng)
    assert rng.getstate() != untouched
    assert after.public_state["draw_pile_count"] == len(after.deck.cards)


def _play_until_the_table_is_full(engine):
    """Eight draws, then twelve cards onto the table."""

    def send(action_type, **payload):
        player_id = engine.get_state().active_player_id
        engine.handle_action(GameAction(player_id, action_type, payload))

    for _ in range(8):
        send("draw")
    for _ in range(12):
        state = engine.get_state()
        hand = next(p.hand.cards for p in state.players if p.player_id == state.active_player_id)
        send("ask", card_ids=[hand[0].card_id])
        send("choose", choice_id="color", value="a")


def test_a_failed_call_does_not_change_what_the_adapter_does_next():
    from cardy.interpreter.errors import EffectError

    def run(with_failure):
        engine = engine_adapter.make_engine(replace(make_config(wave2=True), shuffle_seed=11))
        engine.start_game(NAMES[:2])
        _play_until_the_table_is_full(engine)
        if with_failure:
            state = engine.get_state()
            with pytest.raises(EffectError):
                engine.handle_action(GameAction(state.active_player_id, "churn_fail", {}))
            assert engine.get_state() is state
        engine.handle_action(GameAction(engine.get_state().active_player_id, "churn", {}))
        return engine.get_state()

    assert run(True).deck == run(False).deck, "a failed shuffle must not advance the rng"

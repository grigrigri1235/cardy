"""#133: state fields, the single pipeline, and the ordered checks."""

from __future__ import annotations

import copy
import pickle
import random
from dataclasses import replace
from pathlib import Path

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine import adapter as engine_adapter
from cardy.engine import rules as engine_rules
from cardy.engine.model import make_state, with_hand

from tests.acceptance.engine_pipeline_support import (
    NAMES,
    act,
    hand_ids,
    hand_of,
    make_config,
    new_game,
    tags,
    with_choice,
)

SAMPLE = Path(__file__).resolve().parents[2] / "configs" / "sample.json"


def test_make_state_defaults_for_the_new_fields():
    state = make_state()
    assert dict(state.vars) == {}
    assert state.turn_direction == 1
    assert state.pending_choice is None
    assert state.available_actions == ()
    assert state.public_state["draw_pile_count"] is None
    assert state.public_state["turn_direction"] == 1
    assert dict(state.public_state["fields"]) == {}
    assert all(p.tags == () for p in state.players)
    assert state.game_name == state.config.game_name
    assert state.card_display == state.config.card_display


def test_make_state_accepts_vars_and_turn_direction():
    state = make_state(vars={"x": 1}, turn_direction=-1)
    assert state.vars["x"] == 1
    assert state.turn_direction == -1


def test_start_game_fills_the_new_fields():
    state, _ = new_game()
    assert state.vars["locked"] is False and state.vars["holder"] is None
    assert state.turn_direction == 1
    assert state.pending_choice is None
    assert all(p.tags == () for p in state.players)
    assert set(state.public_state) == {"draw_pile_count", "turn_direction", "fields"}
    assert state.public_state["draw_pile_count"] is None, "rules never use the draw pile"
    assert dict(state.public_state["fields"]) == {"holder": None, "active": "p1", "top": None}
    assert "step" in [a.action_type for a in state.available_actions]


def test_vars_and_public_state_are_read_only():
    state, _ = new_game()
    with pytest.raises(TypeError):
        state.vars["locked"] = True
    with pytest.raises(TypeError):
        state.public_state["turn_direction"] = -1
    with pytest.raises(TypeError):
        state.public_state["fields"]["active"] = "p2"


def test_new_state_survives_deepcopy_and_pickle():
    state, interpreter = new_game()
    state = act(state, interpreter, "claim")
    assert copy.deepcopy(state) == state
    assert pickle.loads(pickle.dumps(state)) == state


def test_public_state_is_computed_after_the_turn_has_moved():
    state, interpreter = new_game()
    state = act(state, interpreter, "claim")
    assert dict(state.public_state["fields"]) == {"holder": "Ann", "active": "p2", "top": None}
    state = act(state, interpreter, "play", card_ids=["p2-2"])
    assert state.public_state["fields"]["top"] == "square"
    assert state.vars["holder"] == "p1"


def test_available_actions_are_for_the_new_active_player():
    state, interpreter = new_game()
    state = with_hand(state, "p2", hand_of("p2", "circle", "star", "square"))
    state = act(state, interpreter, "step")
    offered = {a.action_type: a for a in state.available_actions}
    assert [a.action_type for a in state.available_actions] == [
        "play", "pair", "step", "rest", "again", "jump", "leap", "mark",
        "pass", "claim", "lock", "win_and_jump", "sweep", "boom",
    ], "rules.actions order; an action whose guard raises is not offered"
    play = offered["play"]
    assert (play.label, play.min_cards, play.max_cards) == ("Play a card", 1, 1)
    assert list(play.playable_card_ids) == ["p2-1", "p2-3"], "the star fails its guard"
    assert list(offered["pair"].playable_card_ids) == ["p2-1", "p2-2", "p2-3"]
    assert offered["step"].label == "step"
    assert set(offered["jump"].params_schema) == {"to"}


def test_actions_without_a_playable_card_or_failing_guard_are_not_offered():
    state, interpreter = new_game(2)
    state = with_hand(state, "p1", hand_of("p1", "star"))
    state = with_hand(state, "p2", hand_of("p2", "circle"))
    state = act(state, interpreter, "lock")  # p2 to act: locked, one card
    offered = [a.action_type for a in state.available_actions]
    assert "play" not in offered, "the second guard fails for every card"
    assert "pair" not in offered, "the hand has fewer than min_cards"


def test_last_action_records_label_cards_and_payload():
    state, interpreter = new_game()
    state = act(state, interpreter, "sweep", card_ids=["p1-2"])
    last = state.last_action
    assert (last.player_id, last.username, last.action_type) == ("p1", "Ann", "sweep")
    assert [c.card_id for c in last.cards] == ["p1-2"], "snapshot taken before the effects"
    assert last.summary == "Ann: sweep"
    assert list(last.details["card_ids"]) == ["p1-2"]
    with pytest.raises(TypeError):
        last.details["card_ids"] = []
    state = act(state, interpreter, "play", card_ids=["p2-1"])
    assert state.last_action.summary == "Ben: Play a card"


def test_passed_tag_fills_the_temporary_custom_state_shim():
    state, interpreter = new_game()
    state = act(state, interpreter, "pass")
    assert tags(state)["p1"] == ("passed",)
    assert list(state.custom_state["passed_player_ids"]) == ["p1"]
    with pytest.raises(TypeError):
        state.custom_state["passed_player_ids"] = ()


def test_one_interpreter_is_compiled_for_the_whole_adapter_life(monkeypatch):
    from cardy.interpreter.runtime import RuleInterpreter

    built = []
    original = RuleInterpreter.__init__

    def counting(self, *args, **kwargs):
        built.append(self)
        original(self, *args, **kwargs)

    monkeypatch.setattr(RuleInterpreter, "__init__", counting)
    engine = engine_adapter.make_engine(make_config())
    engine.start_game(NAMES[:3])
    engine.handle_action(GameAction("p1", "step", {}))
    engine.handle_action(GameAction("p2", "step", {}))
    engine.remove_player("p3")
    assert len(built) == 1, "the rules are compiled once, when the adapter is made"


def test_a_passed_in_interpreter_wins_over_the_config_rules():
    from cardy.interpreter.runtime import RuleInterpreter

    state, _ = new_game()
    other = RuleInterpreter(replace_rules_with_only("nod"))
    assert act(state, other, "nod").active_player_id == "p2"
    with pytest.raises(InvalidActionError):
        act(state, other, "step")


def replace_rules_with_only(action):
    return replace(make_config(), rules={"actions": {action: {"effects": []}}})


def test_sample_config_plays_through_the_default_ruleset():
    engine = engine_adapter.make_engine(GameConfig.from_json_file(SAMPLE))
    state = engine.start_game(NAMES[:2])
    offered = state.available_actions
    assert [(a.action_type, a.label, a.min_cards, a.max_cards) for a in offered] == [
        ("play", "Play", 1, 1)
    ]
    cards = hand_ids(state, "p1")
    for action in (
        GameAction("p1", "pass", {}),
        GameAction("p1", "play", {"card_ids": cards[:2]}),
    ):
        with pytest.raises(InvalidActionError):
            engine.handle_action(action)
        assert engine.get_state() is state
    after = engine.handle_action(GameAction("p1", "play", {"card_ids": cards[:1]})).state
    assert after.table.top_card.card_id == cards[0]
    assert after.active_player_id == "p2"
    assert after.turn_number == 1


def _finished(state):
    return replace(state, phase=GamePhase.FINISHED, active_player_id=None)


# name, state change, player, action type, payload, expected error.
# Most rows break two checks at once: the earlier check must win.
REJECTED = [
    ("phase-before-player", _finished, "zz", "step", {}, InvalidActionError),
    ("player-before-turn", None, "zz", "nope", {}, PlayerNotFoundError),
    ("turn-before-type", None, "p2", "nope", {}, OutOfTurnError),
    ("turn-before-choice", lambda s: with_choice(s, "p1"), "p2", "step", {}, OutOfTurnError),
    ("choice-before-cards", lambda s: with_choice(s, "p1"), "p1", "play", {}, InvalidActionError),
    ("choose-without-choice", None, "p1", "choose", {"choice_id": "color", "value": "a"},
     InvalidActionError),
    ("type-before-cards", None, "p1", "nope", {"card_ids": ["zz"]}, InvalidActionError),
    ("cards-missing", None, "p1", "play", {}, InvalidCardError),
    ("cards-empty", None, "p1", "play", {"card_ids": []}, InvalidCardError),
    ("cards-not-a-list", None, "p1", "play", {"card_ids": "p1-1"}, InvalidCardError),
    ("cards-repeated", None, "p1", "pair", {"card_ids": ["p1-1", "p1-1"]}, InvalidCardError),
    ("cards-not-strings", None, "p1", "play", {"card_ids": [1]}, InvalidCardError),
    ("hand-before-count", None, "p1", "play", {"card_ids": ["p1-1", "p2-1"]}, InvalidCardError),
    ("count-before-guard", None, "p1", "pair", {"card_ids": ["p1-2"]}, InvalidActionError),
    ("undeclared-key-before-guard", None, "p1", "play", {"card_ids": ["p1-1"], "x": 1},
     InvalidActionError),
    ("cards-on-a-cardless-action", None, "p1", "step", {"card_ids": ["p1-1"]}, InvalidActionError),
    ("param-missing", None, "p1", "jump", {}, InvalidActionError),
    ("param-wrong-type", None, "p1", "jump", {"to": 2}, InvalidActionError),
    ("param-bool-is-not-int", None, "p1", "leap", {"count": True}, InvalidActionError),
    ("param-below-min", None, "p1", "leap", {"count": 0}, InvalidActionError),
    ("guard-default-error", None, "p1", "pair", {"card_ids": ["p1-1", "p1-2"]},
     InvalidActionError),
]


@pytest.mark.parametrize(
    "change,player,action_type,payload,error",
    [row[1:] for row in REJECTED],
    ids=[row[0] for row in REJECTED],
)
def test_rejected_action_raises_the_first_failing_check_and_changes_nothing(
    change, player, action_type, payload, error
):
    state, interpreter = new_game()
    if change:
        state = change(state)
    before = copy.deepcopy(state)
    rng = random.Random(3)
    rng_before = rng.getstate()
    with pytest.raises(error):
        engine_rules.handle_action(
            state, GameAction(player, action_type, payload), interpreter, rng
        )
    assert state == before
    assert rng.getstate() == rng_before


def test_guards_run_in_list_order_with_their_own_error_and_message():
    state, interpreter = new_game()
    state = with_hand(state, "p2", hand_of("p2", "star", "circle"))
    state = act(state, interpreter, "lock")
    with pytest.raises(InvalidCardError, match="stars stay"):
        act(state, interpreter, "play", card_ids=["p2-1"])
    with pytest.raises(InvalidActionError, match="the game is locked"):
        act(state, interpreter, "play", card_ids=["p2-2"])


def test_a_failing_effect_leaves_no_partial_change():
    from cardy.interpreter.errors import EffectError

    state, interpreter = new_game()
    before = copy.deepcopy(state)
    with pytest.raises(EffectError):
        act(state, interpreter, "boom", card_ids=["p1-1"])
    assert state == before


def test_adapter_keeps_the_same_state_object_after_every_rejection():
    from cardy.interpreter.errors import InterpreterError

    engine = engine_adapter.make_engine(make_config())
    state = engine.start_game(NAMES[:3])
    first_card = hand_ids(state, "p1")[0]
    for player, action_type, payload, error in (
        ("p2", "step", {}, OutOfTurnError),
        ("p1", "nope", {}, InvalidActionError),
        ("p1", "play", {"card_ids": ["zz"]}, InvalidCardError),
        ("p1", "boom", {"card_ids": [first_card]}, InterpreterError),
        ("p1", "jump", {"to": "nobody"}, InterpreterError),
        ("p1", "broken", {}, InterpreterError),
    ):
        with pytest.raises(error):
            engine.handle_action(GameAction(player, action_type, payload))
        assert engine.get_state() is state

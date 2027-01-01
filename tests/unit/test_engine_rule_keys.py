"""The engine reads the new rule keys and hands over the new state values (#133).

The interpreter here is a stand-in: it takes the rules as they are and knows
only the few expressions and blocks used below. So these tests cover the
engine alone.
"""

from __future__ import annotations

import pickle
import random
from dataclasses import replace

import pytest

from cardy.contracts.engine import (
    ACTION_CHOOSE,
    AvailableAction,
    GameAction,
    PendingChoice,
)
from cardy.contracts.errors import InvalidActionError, InvalidCardError
from cardy.engine import rules
from cardy.engine.model import GameState, make_state
from cardy.engine.setup import create_game, start_game
from cardy.interpreter.errors import ExpressionEvalError
from cardy.interpreter.primitives import TurnPlan
from cardy.interpreter.runtime import EffectRun


def _broken(state, names):
    raise ExpressionEvalError("broken", path="")


EXPRESSIONS = {
    "not_a1": lambda state, names: names["card"].card_id != "a1",
    "never": lambda state, names: False,
    "shade": lambda state, names: state.vars["shade"],
    "turns": lambda state, names: state.turn_number,
    "broken": _broken,
}

BLOCKS = {
    "pick": lambda state, names: _set_shade(state, names["choice"]),
    "mark": lambda state, names: _set_shade(state, "marked"),
    "reverse": lambda state, names: replace(
        state, turn_direction=-state.turn_direction
    ),
}


def _set_shade(state: GameState, value: str) -> GameState:
    return replace(state, vars={**state.vars, "shade": value})


class StandIn:
    def __init__(self, rule_set: dict) -> None:
        self.rules = rule_set
        self.ran: list[tuple] = []

    def default_plan(self) -> TurnPlan:
        return TurnPlan("advance", 1, None)

    def evaluate(
        self, expression, state, *, names=None, removed_seat=None, path=""
    ):
        return EXPRESSIONS[expression](state, names or {})

    def run(
        self,
        effects,
        state,
        *,
        names=None,
        rng=None,
        plan=None,
        steps=0,
        removed_seat=None,
        path="",
    ):
        self.ran.append((path, state.active_player_id, dict(names or {})))
        for effect in effects:
            state = BLOCKS[effect["do"]](state, names)
        return EffectRun(state, plan, rng or random.Random(), steps + len(effects))


def _action(**values) -> dict:
    return {"past_tense": "did it", "effects": [], **values}


RULES = {
    "initial_vars": {"shade": "none"},
    "setup": {"effects": [{"do": "mark"}]},
    "actions": {
        "play": _action(
            min_cards=1,
            max_cards=1,
            past_tense="played",
            validate=[
                {
                    "when": "not_a1",
                    "error_type": "invalid_card",
                    "error_message": "Not that one.",
                }
            ],
        ),
        "discard_some": _action(min_cards=1, max_cards=2),
        "draw_card": _action(past_tense="drew a card"),
        "knock": _action(label="Knock!", kind="simple", style="primary"),
        "never": _action(
            validate=[{"when": "never", "error_message": "Not now."}]
        ),
    },
    "choices": {
        "shade": {
            "prompt": "Pick one",
            "options": ["red", "blue"],
            "on_resolve": [{"do": "pick"}],
            "on_cancel": [{"do": "reverse"}],
        }
    },
    "public_state_view": [
        {"key": "shade", "label": "Shade", "value": "shade"},
        {"key": "turns", "label": "Turns", "value": "turns"},
    ],
}

SEATS = [("p1", "A", ["a1", "a2"]), ("p2", "B", ["b1", "b2"]), ("p3", "C", ["c1"])]


def _state(**values) -> GameState:
    return make_state(
        **{"players": SEATS, "vars": {"shade": "none"}, **values}
    )


def _act(state, action_type, payload=None, player="p1", rule_set=RULES):
    action = GameAction(player, action_type, payload or {})
    return rules.handle_action(state, action, StandIn(rule_set))


def _offered(rule_set=RULES) -> dict[str, AvailableAction]:
    state = rules.refresh_view(_state(), StandIn(rule_set))
    return {action.action_type: action for action in state.available_actions}


def test_available_action_defaults_and_pickles_kind_and_style() -> None:
    plain = AvailableAction("pass", "Pass")
    assert (plain.kind, plain.style) == ("simple", "secondary")
    other = AvailableAction("play", "Play", kind="card_selection", style="primary")
    assert pickle.loads(pickle.dumps(other)) == other


def test_left_out_label_kind_and_style_are_filled() -> None:
    offered = _offered()
    assert {
        name: (a.label, a.kind, a.style, a.min_cards, a.max_cards)
        for name, a in offered.items()
    } == {
        "play": ("Play Card", "card_selection", "primary", 1, 1),
        "discard_some": ("Discard Some Cards", "card_selection", "primary", 1, 2),
        "draw_card": ("Draw Card", "simple", "secondary", 0, 0),
        "knock": ("Knock!", "simple", "primary", 0, 0),
    }
    assert offered["play"].playable_card_ids == ("a2",)
    assert offered["draw_card"].params_schema == {}


def test_validate_raises_by_error_type_with_its_message() -> None:
    with pytest.raises(InvalidCardError, match="Not that one."):
        _act(_state(), "play", {"card_ids": ["a1"]})
    with pytest.raises(InvalidActionError, match="Not now."):
        _act(_state(), "never")


def test_summary_is_the_past_tense() -> None:
    assert _act(_state(), "draw_card").last_action.summary == "drew a card"
    assert _act(_state(), "play", {"card_ids": ["a2"]}).last_action.summary == "played"


def test_choice_runs_on_resolve_with_the_name_choice() -> None:
    state = _state(pending_choice=PendingChoice("shade", "p1", "Pick one"))
    interpreter = StandIn(RULES)
    action = GameAction("p1", ACTION_CHOOSE, {"choice_id": "shade", "value": "red"})
    new = rules.handle_action(state, action, interpreter)
    assert new.vars["shade"] == "red"
    assert new.last_action.summary == "chose red"
    path, _, names = interpreter.ran[0]
    assert path == "rules.choices.shade.on_resolve"
    assert names == {"player_id": "p1", "choice": "red"}


def test_choice_refuses_a_value_that_is_not_an_option() -> None:
    state = _state(pending_choice=PendingChoice("shade", "p1", "Pick one"))
    with pytest.raises(InvalidActionError, match="not one of the options"):
        _act(state, ACTION_CHOOSE, {"choice_id": "shade", "value": "green"})


def test_setup_takes_initial_vars_and_runs_setup_effects() -> None:
    interpreter = StandIn({**RULES, "setup": {"effects": []}})
    lobby = create_game(make_state().config)
    players = [("p1", "A"), ("p2", "B")]
    state = start_game(lobby, players, random.Random(1), StandIn(RULES))
    assert state.vars["shade"] == "marked"
    plain = start_game(lobby, players, random.Random(1), interpreter)
    assert plain.vars["shade"] == "none"


def test_fields_are_read_only_entries_in_config_order() -> None:
    state = rules.refresh_view(_state(), StandIn(RULES))
    fields = state.public_state["fields"]
    assert isinstance(fields, tuple)
    assert [dict(f) for f in fields] == [
        {"key": "shade", "label": "Shade", "value": "none"},
        {"key": "turns", "label": "Turns", "value": 0},
    ]
    with pytest.raises(TypeError):
        fields[0]["value"] = "red"
    assert pickle.loads(pickle.dumps(state)).public_state == state.public_state


def test_fields_are_empty_without_a_view() -> None:
    bare = {"actions": RULES["actions"]}
    assert rules.refresh_view(_state(), StandIn(bare)).public_state["fields"] == ()
    assert make_state().public_state["fields"] == ()


def test_a_field_that_fails_during_a_removal_has_no_value() -> None:
    view = [{"key": "bad", "label": "Bad", "value": "broken"}]
    interpreter = StandIn({**RULES, "public_state_view": view})
    new = rules.remove_player(_state(), "p3", interpreter)
    assert [dict(f) for f in new.public_state["fields"]] == [
        {"key": "bad", "label": "Bad", "value": None}
    ]
    with pytest.raises(ExpressionEvalError):
        rules.refresh_view(_state(), interpreter)


def test_the_turn_moves_before_on_cancel_reverses_the_direction() -> None:
    state = _state(
        active_player_id="p2",
        pending_choice=PendingChoice("shade", "p2", "Pick one"),
    )
    interpreter = StandIn(RULES)
    new = rules.remove_player(state, "p2", interpreter)
    assert (new.active_player_id, new.turn_direction) == ("p3", -1)
    assert new.pending_choice is None
    path, active_during_rules, _ = interpreter.ran[0]
    assert (path, active_during_rules) == ("rules.choices.shade.on_cancel", "p3")

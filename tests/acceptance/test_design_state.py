"""What the new rule fields put on the engine state, and what effects do."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import AvailableAction, ChoiceOption, GameAction
from cardy.contracts.errors import EngineError, InvalidActionError, InvalidCardError
from cardy.engine.adapter import make_engine
from cardy.interpreter.errors import ExpressionEvalError

A, B, C = "a", "b", "c"


def _do(do, **args):
    return {"do": do, **args}


def _var(name, value, **extra):
    return _do("set_var", name=name, value=value, **extra)


def _action(*effects, **fields):
    return {"past_tense": "acted", "effects": list(effects), **fields}


def _start(actions, *, card_display=None, **sections):
    config = GameConfig.from_dict({
        "deck_size": 16,
        "initial_hand_size": 3,
        "min_players": 2,
        "max_players": 3,
        "shuffle_seed": 5,
        "deck": {"groups": [{"cartesian": {"shape": ["circle", "star"]}, "copies": 8}]},
        "card_display": card_display,
        "rules": {"actions": actions, **sections},
    })
    engine = make_engine(config)
    engine.start_game([(A, "Ann"), (B, "Ben"), (C, "Cat")])
    return engine


def _act(engine, action_type, payload=None):
    actor = engine.get_state().active_player_id
    return engine.handle_action(GameAction(actor, action_type, payload or {})).state


def _hand(engine, player_id):
    (player,) = [p for p in engine.get_state().players if p.player_id == player_id]
    return [card.card_id for card in player.hand.cards]


def _offered(engine):
    return {a.action_type: a for a in engine.get_state().available_actions}


# --- available actions ------------------------------------------------------

def test_available_action_gains_kind_and_style_as_last_fields():
    names = [field.name for field in dataclasses.fields(AvailableAction)]
    assert names[-2:] == ["kind", "style"]
    action = AvailableAction("draw", "Draw")
    assert (action.kind, action.style) == ("simple", "secondary")


@pytest.mark.parametrize(
    ("fields", "kind", "style"),
    [
        ({}, "simple", "secondary"),
        ({"max_cards": 1, "min_cards": 1}, "card_selection", "primary"),
        ({"kind": "simple"}, "simple", "secondary"),
        ({"kind": "card_selection", "max_cards": 2}, "card_selection", "primary"),
        ({"style": "primary"}, "simple", "primary"),
        ({"max_cards": 1, "style": "secondary"}, "card_selection", "secondary"),
    ],
    ids=["plain", "takes-cards", "simple", "card_selection", "primary-simple",
         "secondary-cards"],
)
def test_offered_action_has_kind_style_and_counts(fields, kind, style):
    offered = _offered(_start({"go": _action(**fields)}))["go"]

    assert (offered.kind, offered.style) == (kind, style)
    assert offered.min_cards == fields.get("min_cards", 0)
    assert offered.max_cards == fields.get("max_cards", 0)
    assert isinstance(offered.params_schema, Mapping) and not offered.params_schema


@pytest.mark.parametrize(
    ("name", "fields", "label"),
    [
        ("draw", {}, "Draw"),
        ("end_turn", {}, "End Turn"),
        ("play", {"max_cards": 1}, "Play Card"),
        ("swap_out", {"max_cards": 2}, "Swap Out Cards"),
        ("play", {"max_cards": 1, "label": "Throw"}, "Throw"),
    ],
)
def test_label_left_out_comes_from_the_action_type(name, fields, label):
    assert _offered(_start({name: _action(**fields)}))[name].label == label


# --- last action and choices ------------------------------------------------

def _choice_game(card_display=None, options=("red", "blue")):
    return _start(
        {"ask": _action(_do("request_choice", choice_id="pick"), past_tense="asked")},
        card_display=card_display,
        initial_vars={"picked": None},
        choices={"pick": {
            "prompt": "Pick one",
            "options": list(options),
            "on_resolve": [_var("picked", "choice")],
        }},
    )


def test_summary_is_exactly_past_tense():
    engine = _start({"draw": _action(past_tense="drew a card")})

    assert _act(engine, "draw").last_action.summary == "drew a card"


@pytest.mark.parametrize(
    ("card_display", "accent"),
    [
        (None, None),
        ({"accent_attr": "shape", "accent_colors": {"red": "#112233"}}, "#112233"),
    ],
    ids=["no-card_display", "accent-colors"],
)
def test_open_choice_offers_string_options_and_no_actions(card_display, accent):
    engine = _choice_game(card_display)

    state = _act(engine, "ask")

    assert state.available_actions == ()
    assert state.pending_choice.player_id == A
    assert state.pending_choice.options == (
        ChoiceOption("red", "red", accent),
        ChoiceOption("blue", "blue", None),
    )


def test_chosen_option_runs_on_resolve_and_is_the_summary():
    engine = _choice_game()
    _act(engine, "ask")

    state = _act(engine, "choose", {"choice_id": "pick", "value": "red"})

    assert state.vars["picked"] == "red"
    assert state.last_action.summary == "chose red"
    assert state.pending_choice is None
    assert state.available_actions


# --- public state fields ----------------------------------------------------

def test_fields_are_read_only_entries_in_config_order():
    view = [
        {"key": "zed", "label": "Zed", "value": "vars.n"},
        {"key": "amy", "label": "Amy", "value": "player_name(active_player_id)"},
    ]
    engine = _start({"go": _action()}, initial_vars={"n": 4}, public_state_view=view)

    fields = engine.get_state().public_state["fields"]

    assert isinstance(fields, tuple)
    assert [dict(entry) for entry in fields] == [
        {"key": "zed", "label": "Zed", "value": 4},
        {"key": "amy", "label": "Amy", "value": "Ann"},
    ]
    with pytest.raises(TypeError):
        fields[0]["value"] = 9


def test_fields_are_empty_without_a_view():
    assert _start({"go": _action()}).get_state().public_state["fields"] == ()


def test_field_that_fails_during_a_removal_has_no_value():
    engine = _start(
        {"go": _action()},
        initial_vars={"tag": "x"},
        triggers={"on_player_removed": [_var("tag", 5)]},
        public_state_view=[
            {"key": "n", "label": "N", "value": "count(players_with_tag(vars.tag))"},
            {"key": "tag", "label": "Tag", "value": "vars.tag"},
        ],
    )

    state = engine.remove_player(B).state

    assert [entry["value"] for entry in state.public_state["fields"]] == [None, 5]


# --- `if` on an effect ------------------------------------------------------

def test_if_beside_do_sees_earlier_effects_and_skips_arguments():
    engine = _start(
        {"go": _action(
            _var("n", 1),
            _var("seen", True, **{"if": "vars.n == 1"}),
            # Would fail if it were evaluated.
            _var("seen", "count(vars.n)", **{"if": "false"}),
        )},
        initial_vars={"n": 0, "seen": False},
    )

    assert _act(engine, "go").vars["seen"] is True


def test_if_beside_do_that_is_not_bool_fails_with_its_path():
    engine = _start(
        {"go": _action(_var("n", 1), _var("n", 2), _var("n", 3, **{"if": "vars.n"}))},
        initial_vars={"n": 0},
    )

    with pytest.raises(ExpressionEvalError) as refused:
        _act(engine, "go")
    assert "rules.actions.go.effects[2].if" in str(refused.value)


@pytest.mark.parametrize("condition", ["true", "false"])
def test_effect_with_if_counts_as_one_step(condition):
    step = _var("n", 1, **{"if": condition})

    _act(_start({"go": _action(*[step] * 128)}, initial_vars={"n": 0}), "go")
    engine = _start({"go": _action(*[step] * 129)}, initial_vars={"n": 0})
    with pytest.raises(EngineError, match="128"):
        _act(engine, "go")


def test_if_beside_do_adds_no_nesting_depth():
    effect = _var("n", 1, **{"if": "true"})
    for _ in range(32):
        effect = {"if": "true", "then": [effect]}

    assert _act(_start({"go": _action(effect)}, initial_vars={"n": 0}), "go").vars["n"] == 1


# --- guards -----------------------------------------------------------------

@pytest.mark.parametrize(
    ("extra", "error", "code"),
    [
        ({"error_type": "invalid_card"}, InvalidCardError, "INVALID_CARD"),
        ({"error_type": "invalid_action"}, InvalidActionError, "INVALID_ACTION"),
        ({}, InvalidActionError, "INVALID_ACTION"),
    ],
    ids=["invalid_card", "invalid_action", "default"],
)
def test_failed_check_raises_its_error_with_the_message(extra, error, code):
    guard = {"when": "false", "error_message": "Not today.", **extra}
    engine = _start({"go": _action(validate=[guard])})

    with pytest.raises(error, match="Not today") as refused:
        _act(engine, "go")
    assert refused.value.code == code


# --- expressions and names --------------------------------------------------

@pytest.mark.parametrize(
    ("written", "stored"),
    [("null", None), ("true", True), ("3", 3), ("'null'", "null"),
     (None, None), (False, False), (7, 7)],
)
def test_string_value_is_an_expression(written, stored):
    engine = _start({"go": _action(_var("v", written))}, initial_vars={"v": "start"})

    value = _act(engine, "go").vars["v"]

    assert value == stored and type(value) is type(stored)


def test_player_id_names_of_an_action_and_a_removal():
    engine = _start(
        {"go": _action(_var("me", "player.id"))},
        initial_vars={"me": None, "gone": None, "also": None, "active": None},
        triggers={"on_player_removed": [
            _var("gone", "removed_player.id"),
            _var("also", "removed_player_id"),
            _var("active", "active_player_id"),
        ]},
    )
    assert _act(engine, "go").vars["me"] == A

    state = engine.remove_player(C).state

    assert dict(state.vars) == {"me": A, "gone": C, "also": C, "active": B}


@pytest.mark.parametrize(
    ("extra", "active"), [({}, B), ({"steps": 2}, C)], ids=["default", "two"]
)
def test_advance_turn_takes_steps(extra, active):
    engine = _start({"go": _action(_do("advance_turn", **extra))})

    assert _act(engine, "go").active_player_id == active


# --- a player leaves --------------------------------------------------------

def test_chooser_who_leaves_passes_the_turn_before_on_cancel_reverses():
    engine = _start(
        {"ask": _action(
            _do("request_choice", choice_id="pick", player="next_player_id(player.id)")
        )},
        choices={"pick": {
            "prompt": "Pick one",
            "options": ["red"],
            "on_resolve": [],
            "on_cancel": [_do("reverse_direction")],
        }},
    )
    before = _act(engine, "ask")
    assert (before.pending_choice.player_id, before.active_player_id) == (B, B)
    assert before.turn_direction == 1

    state = engine.remove_player(B).state

    assert state.pending_choice is None
    assert state.turn_direction == -1
    assert state.active_player_id == C

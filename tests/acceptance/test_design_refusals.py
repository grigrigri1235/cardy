"""Old spellings and author mistakes are refused at load, naming the JSON path.

Every case changes one thing in a small config that is otherwise correct.
"""

from __future__ import annotations

import copy

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.engine.adapter import make_engine
from cardy.interpreter.schema import validate_rules

PLAY = "rules.actions.play"
GUARD = f"{PLAY}.validate[0]"
EFFECT = f"{PLAY}.effects[1]"
CHOICE = "rules.choices.pick"
VIEW = "rules.public_state_view"
GROUP = "deck.groups[0]"


def _base():
    return {
        "deck_size": 8,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 2,
        "deck": {"groups": [{
            "cartesian": {"shape": ["circle", "star"], "size": ["1", "2"]},
            "copies": 2,
        }]},
        "rules": {
            "orderings": {"sizes": ["1", "2"]},
            "initial_vars": {"mode": None},
            "turn_order": {"skip_tagged": "out"},
            "setup": {"effects": []},
            "actions": {
                "play": {
                    "kind": "card_selection",
                    "style": "primary",
                    "min_cards": 1,
                    "max_cards": 1,
                    "past_tense": "played",
                    "validate": [{
                        "when": "card.shape != 'star'",
                        "error_type": "invalid_card",
                        "error_message": "No stars.",
                    }],
                    "effects": [{"do": "move_cards", "to": "table"}],
                },
                "rest": {"past_tense": "rested", "effects": []},
            },
            "choices": {"pick": {
                "prompt": "Pick",
                "options": ["red", "blue"],
                "on_resolve": [{"do": "set_var", "name": "mode", "value": "choice"}],
                "on_cancel": [],
            }},
            "triggers": {"on_player_removed": []},
            "public_state_view": [{"key": "mode", "label": "Mode", "value": "vars.mode"}],
        },
    }


# --- small edits -----------------------------------------------------------

def _walk(data, path):
    for part in path:
        data = data[part]
    return data


def _set(*path, value):
    return lambda data: _walk(data, path[:-1]).__setitem__(path[-1], value)


def _drop(*path):
    return lambda data: _walk(data, path[:-1]).pop(path[-1])


def _rename(*path, new):
    def edit(data):
        entry = _walk(data, path[:-1])
        entry[new] = entry.pop(path[-1])
    return edit


def _add(effect):
    return lambda data: data["rules"]["actions"]["play"]["effects"].append(effect)


R = ("rules",)
P = ("rules", "actions", "play")
G = (*P, "validate", 0)
C = ("rules", "choices", "pick")
V = ("rules", "public_state_view")
D = ("deck", "groups", 0)


def _case(name, edit, *expected):
    """*expected*: the message names at least one of these."""
    return pytest.param(edit, expected, id=name)


def _when(expression):
    return _set(*G, "when", value=expression)


DECK_CASES = [
    _case("old-for_each", _rename(*D, "cartesian", new="for_each"), GROUP),
    _case("old-attributes", _set(*D, value={"attributes": {"shape": "circle"}, "copies": 8}),
          GROUP),
    _case("cartesian-empty-object", _set(*D, "cartesian", value={}), GROUP),
    _case("cartesian-not-object", _set(*D, "cartesian", value=["circle"]), f"{GROUP}.cartesian"),
    _case("cartesian-empty-list", _set(*D, "cartesian", "shape", value=[]), f"{GROUP}.cartesian"),
    _case("cartesian-not-list", _set(*D, "cartesian", "shape", value="circle"),
          f"{GROUP}.cartesian"),
    _case("cartesian-repeat", _set(*D, "cartesian", "shape", value=["star", "star"]),
          f"{GROUP}.cartesian"),
    _case("cards-empty", _set(*D, value={"cards": []}), f"{GROUP}.cards"),
    _case("cards-not-list", _set(*D, value={"cards": {"shape": "star"}}), f"{GROUP}.cards"),
    _case("cards-entry-not-object", _set(*D, value={"cards": ["star"], "copies": 8}),
          f"{GROUP}.cards"),
    _case("both-cartesian-and-cards", _set(*D, "cards", value=[{"shape": "star"}]), GROUP),
    _case("neither-cartesian-nor-cards", _drop(*D, "cartesian"), GROUP),
    _case("copies-zero", _set(*D, "copies", value=0), f"{GROUP}.copies"),
    _case("copies-text", _set(*D, "copies", value="2"), f"{GROUP}.copies"),
    _case("copies-bool", _set(*D, "copies", value=True), f"{GROUP}.copies"),
]

RULE_CASES = [
    # Old spellings.
    _case("old-vars", _rename(*R, "initial_vars", new="vars"), "rules.vars"),
    _case("old-turn", _rename(*R, "turn_order", new="turn"), "rules.turn"),
    _case("old-setup-list", _set(*R, "setup", value=[]), "rules.setup"),
    _case("old-guards", _rename(*P, "validate", new="guards"), f"{PLAY}.guards"),
    _case("old-check", _rename(*G, "when", new="check"), GUARD),
    _case("old-error", _rename(*G, "error_type", new="error"), f"{GUARD}.error"),
    _case("old-error-code", _set(*G, "error_type", value="INVALID_CARD"), f"{GUARD}.error_type"),
    _case("old-action-code", _set(*G, "error_type", value="INVALID_ACTION"),
          f"{GUARD}.error_type"),
    _case("old-message", _rename(*G, "error_message", new="message"), GUARD),
    _case("old-order_index", _when("order_index(card.size, 'sizes') == 0"), f"{GUARD}.when"),
    _case("old-in_ordering", _when("in_ordering(card.size, 'sizes')"), f"{GUARD}.when"),
    _case("old-player_id", _when("player_id == active_player_id"), f"{GUARD}.when"),
    _case("old-player.id-field", _when("player.player_id == active_player_id"),
          f"{GUARD}.when"),
    _case("old-removed_player.player_id",
          _set(*R, "triggers", "on_player_removed", value=[
              {"do": "set_var", "name": "mode", "value": "removed_player.player_id"}]),
          "rules.triggers.on_player_removed[0].value"),
    _case("old-choice-effects", _rename(*C, "on_resolve", new="effects"),
          f"{CHOICE}.effects", f"{CHOICE}.on_resolve"),
    _case("old-option-objects", _set(*C, "options", value=[{"value": "red"}]),
          f"{CHOICE}.options"),
    _case("old-name-option", _set(*C, "on_resolve", 0, "value", value="option"),
          f"{CHOICE}.on_resolve[0].value"),
    _case("old-view-object", _set(*V, value={"mode": "vars.mode"}), VIEW),
    _case("old-advance_turn-count", _add({"do": "advance_turn", "count": 1}), f"{EFFECT}.count"),
    # Mistakes.
    _case("vars-list-value", _set(*R, "initial_vars", "mode", value=[1]),
          "rules.initial_vars.mode"),
    _case("turn_order-unknown-key", _set(*R, "turn_order", "x", value=1), "rules.turn_order.x"),
    _case("setup-without-effects", _set(*R, "setup", value={}), "rules.setup"),
    _case("setup-extra-key", _set(*R, "setup", "x", value=1), "rules.setup.x"),
    _case("kind-unknown", _set(*P, "kind", value="cards"), f"{PLAY}.kind"),
    _case("card_selection-without-max", lambda d: (
        d["rules"]["actions"]["play"].pop("max_cards"),
        d["rules"]["actions"]["play"].pop("min_cards")), PLAY),
    _case("card_selection-max-zero", lambda d: d["rules"]["actions"]["play"].update(
        min_cards=0, max_cards=0), PLAY),
    _case("simple-with-max", _set(*P, "kind", value="simple"), PLAY),
    _case("style-unknown", _set(*P, "style", value="danger"), f"{PLAY}.style"),
    _case("past_tense-missing", _drop(*P, "past_tense"), f"{PLAY}.past_tense"),
    _case("past_tense-empty", _set(*P, "past_tense", value=""), f"{PLAY}.past_tense"),
    _case("past_tense-not-text", _set(*P, "past_tense", value=5), f"{PLAY}.past_tense"),
    _case("when-missing", _drop(*G, "when"), f"{GUARD}.when"),
    _case("when-not-bool", _when("1"), f"{GUARD}.when"),
    _case("error_type-unknown", _set(*G, "error_type", value="nope"), f"{GUARD}.error_type"),
    _case("error_message-missing", _drop(*G, "error_message"), f"{GUARD}.error_message"),
    _case("error_message-empty", _set(*G, "error_message", value=""), f"{GUARD}.error_message"),
    _case("order_index-unquoted", _when("order_index(sizes, card.size) == 0"), f"{GUARD}.when"),
    _case("order_index-undeclared", _when("order_index('nope', card.size) == 0"),
          f"{GUARD}.when"),
    _case("in_ordering-unquoted", _when("in_ordering(card.size, card.size)"), f"{GUARD}.when"),
    _case("in_ordering-undeclared", _when("in_ordering('nope', card.size)"), f"{GUARD}.when"),
    _case("draw_cards-count-null",
          _add({"do": "draw_cards", "player": "player.id", "count": "null"}), f"{EFFECT}.count"),
    _case("skip_turns-count-null", _add({"do": "skip_turns", "count": "null"}),
          f"{EFFECT}.count"),
    _case("steps-zero", _add({"do": "advance_turn", "steps": 0}), f"{EFFECT}.steps"),
    _case("steps-null", _add({"do": "advance_turn", "steps": "null"}), f"{EFFECT}.steps"),
    _case("do-with-then", _add({"do": "repeat_turn", "if": "true", "then": []}),
          f"{EFFECT}.then"),
    _case("do-with-else", _add({"do": "repeat_turn", "if": "true", "else": []}),
          f"{EFFECT}.else"),
    _case("do-if-not-bool", _add({"do": "repeat_turn", "if": "1"}), f"{EFFECT}.if"),
    _case("if-not-bool", _add({"if": "'yes'", "then": []}), f"{EFFECT}.if"),
    _case("if-without-then", _add({"if": "true"}), f"{EFFECT}.then"),
    _case("then-without-if", _add({"then": []}), EFFECT),
    _case("on_resolve-missing", _drop(*C, "on_resolve"), f"{CHOICE}.on_resolve"),
    _case("on_resolve-not-list", _set(*C, "on_resolve", value={}), f"{CHOICE}.on_resolve"),
    _case("options-empty", _set(*C, "options", value=[]), f"{CHOICE}.options"),
    _case("options-not-list", _set(*C, "options", value="red"), f"{CHOICE}.options"),
    _case("options-repeat", _set(*C, "options", value=["red", "red"]), f"{CHOICE}.options"),
    _case("options-empty-text", _set(*C, "options", value=[""]), f"{CHOICE}.options"),
    _case("options-number", _set(*C, "options", value=[1]), f"{CHOICE}.options"),
    _case("choice-name-in-guard", _when("choice == 'red'"), f"{GUARD}.when"),
    _case("choice-name-in-on_cancel",
          _set(*C, "on_cancel", value=[{"do": "set_var", "name": "mode", "value": "choice"}]),
          f"{CHOICE}.on_cancel[0].value"),
    _case("view-not-list", _set(*V, value="vars.mode"), VIEW),
    _case("view-key-missing", _drop(*V, 0, "key"), f"{VIEW}[0].key"),
    _case("view-label-missing", _drop(*V, 0, "label"), f"{VIEW}[0].label"),
    _case("view-value-missing", _drop(*V, 0, "value"), f"{VIEW}[0].value"),
    _case("view-key-empty", _set(*V, 0, "key", value=""), f"{VIEW}[0].key"),
    _case("view-label-empty", _set(*V, 0, "label", value=""), f"{VIEW}[0].label"),
    _case("view-key-not-text", _set(*V, 0, "key", value=1), f"{VIEW}[0].key"),
    _case("view-key-repeat",
          lambda d: d["rules"]["public_state_view"].append(
              {"key": "mode", "label": "Again", "value": "1"}),
          f"{VIEW}[1]"),
]


def _edited(edit):
    data = copy.deepcopy(_base())
    edit(data)
    return data


def _check_base():
    # Without this, a case could pass because the base itself is refused.
    make_engine(GameConfig.from_dict(_base()))


@pytest.mark.parametrize(("edit", "expected"), DECK_CASES)
def test_deck_mistake_is_refused(edit, expected):
    _check_base()

    with pytest.raises(InvalidConfigError) as refused:
        GameConfig.from_dict(_edited(edit))

    message = str(refused.value)
    assert any(path in message for path in expected), f"{message!r} lacks {expected}"


@pytest.mark.parametrize(("edit", "expected"), RULE_CASES)
def test_rule_mistake_is_refused(edit, expected):
    _check_base()
    config = GameConfig.from_dict(_edited(edit))

    for load in (validate_rules, make_engine):
        with pytest.raises(InvalidConfigError) as refused:
            load(config)
        message = str(refused.value)
        assert any(path in message for path in expected), f"{message!r} lacks {expected}"


def test_cartesian_and_cards_groups_expand_in_order():
    wild = {"shape": "wild"}
    config = GameConfig.from_dict({
        "deck_size": 14,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 2,
        "deck": {"groups": [
            {"cartesian": {"shape": ["circle", "star"], "size": ["1", "2", "3"]},
             "copies": 2},
            {"cards": [wild, wild]},
        ]},
    })

    expected = [
        {"shape": shape, "size": size}
        for shape in ("circle", "star")
        for size in ("1", "2", "3")
        for _ in range(2)
    ] + [wild, wild]
    assert [dict(card) for card in config.deck] == expected

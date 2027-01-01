import copy

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.interpreter import RuleInterpreter, validate_rules
from cardy.interpreter.errors import InterpreterError

GOOD = {
    "orderings": {"sizes": ["1", "2"]},
    "vars": {"holder": None},
    "turn": {"skip_tagged": "out"},
    "setup": [{"do": "set_var", "name": "holder", "value": None}],
    "actions": {
        "play": {
            "label": "Play",
            "min_cards": 1,
            "max_cards": 1,
            "params_schema": {
                "n": {"type": "integer", "min": 1, "max": 3, "default": 2},
                "c": {"type": "option", "options": [{"value": "a", "label": "A"}]},
            },
            "guards": [
                {"check": "in_ordering(card.size, 'sizes') and params.n > 0", "message": "No."}
            ],
            "effects": [
                {"do": "move_cards"},
                {"if": "card.size == '2'", "then": [{"do": "repeat_turn"}], "else": []},
                {"do": "set_var", "name": "holder", "value": "player_id"},
            ],
        }
    },
    "choices": {
        "pick": {
            "prompt": "Pick",
            "options": [{"value": "a", "accent_hex": "#00ff00"}],
            "effects": [{"do": "set_var", "name": "holder", "value": "option"}],
            "on_cancel": [{"do": "add_player_tag", "player": "player_id", "tag": "out"}],
        }
    },
    "triggers": {
        "on_player_removed": [
            {"do": "set_turn", "player": "next_player_id(removed_player_id)"}
        ]
    },
    "public_state_view": {"holder": "player_name(vars.holder)"},
}


def config(rules):
    return GameConfig(
        deck_size=4,
        initial_hand_size=1,
        min_players=2,
        max_players=2,
        deck={"groups": [{"for_each": {"size": ["1", "2"]}, "copies": 2}]},
        rules=rules,
    )


def test_a_good_rule_section_and_no_rule_section_pass():
    assert validate_rules(config(GOOD)) is None
    assert validate_rules(config(None)) is None


def changed(where, value):
    """GOOD with the entry at the dotted *where* set to *value* (``...`` deletes)."""
    rules = copy.deepcopy(GOOD)
    *parents, last = [int(k) if k.isdigit() else k for k in where.split(".")]
    target = rules
    for key in parents:
        target = target[key]
    if value is ...:
        del target[last]
    else:
        target[last] = value
    return rules


PLAY = "actions.play"
EFFECT = f"{PLAY}.effects.0"
CHECK = f"{PLAY}.guards.0.check"
SET = f"{PLAY}.effects.2"
REMOVED = "triggers.on_player_removed.0"


def do(block, **args):
    return {"do": block, **args}


@pytest.mark.parametrize(
    "where, value, path",
    [
        # keys and types
        ("extra", 1, "rules.extra"),
        ("actions", ..., "rules.actions"),
        ("actions", {}, "rules.actions"),
        ("actions.choose", {"effects": []}, "rules.actions.choose"),
        ("orderings.sizes", [], "rules.orderings.sizes"),
        ("orderings.sizes", ["1", "1"], "rules.orderings.sizes"),
        ("vars.holder", [], "rules.vars.holder"),
        ("vars.a b", 1, "rules.vars.a b"),
        ("turn.other", 1, "rules.turn.other"),
        ("setup", {}, "rules.setup"),
        ("triggers.on_win", [], "rules.triggers.on_win"),
        (f"{PLAY}.effects", ..., "rules.actions.play.effects"),
        (f"{PLAY}.label", "", "rules.actions.play.label"),
        (f"{PLAY}.min_cards", 2, "rules.actions.play.min_cards"),
        (f"{PLAY}.max_cards", True, "rules.actions.play.max_cards"),
        (f"{PLAY}.counts_as_turn", 1, "rules.actions.play.counts_as_turn"),
        (f"{PLAY}.guards.0.message", ..., "guards[0].message"),
        (f"{PLAY}.guards.0.error", "OTHER", "guards[0].error"),
        (f"{PLAY}.params_schema.card_ids", {"type": "string"}, "params_schema.card_ids"),
        (f"{PLAY}.params_schema.n.type", "float", "params_schema.n.type"),
        (f"{PLAY}.params_schema.n.default", True, "params_schema.n.default"),
        (f"{PLAY}.params_schema.n.min", 4, "params_schema.n.min"),
        (f"{PLAY}.params_schema.c.options", ..., "params_schema.c.options"),
        ("choices.pick.prompt", ..., "rules.choices.pick.prompt"),
        ("choices.pick.options", [], "rules.choices.pick.options"),
        ("choices.pick.options.0.accent_hex", "red", "options[0].accent_hex"),
        # effects
        (EFFECT, do("fly"), "effects[0].do"),
        (EFFECT, {}, "effects[0].do"),
        (EFFECT, do("move_cards", cards_="cards"), "effects[0].cards_"),
        (EFFECT, do("add_player_tag", player="player_id"), "effects[0].tag"),
        (EFFECT, do("clear_pile", pile="hand"), "effects[0].pile"),
        (EFFECT, do("move_cards", to="hand"), "effects[0].to"),
        (EFFECT, do("advance_turn", count=0), "effects[0].count"),
        (EFFECT, do("advance_turn", count=1.5), "effects[0].count"),
        (EFFECT, {"if": "true"}, "effects[0].then"),
        ("setup.0", do("repeat_turn"), "rules.setup[0].do"),
        ("setup.0", do("move_cards", **{"from": "deck"}), "rules.setup[0].cards"),
        ("choices.pick.effects.0", do("move_cards"), "effects[0].cards"),
        ("choices.pick.on_cancel.0", do("set_turn", player="player_id"), "on_cancel[0].do"),
        (REMOVED, do("repeat_turn"), "on_player_removed[0].do"),
        # references
        (SET + ".name", "nobody", "effects[2].name"),
        (CHECK, "vars.nobody == null", "guards[0].check"),
        (CHECK, "in_ordering(card.size, 'nope')", "guards[0].check"),
        (CHECK, "in_ordering(card.size, vars.holder)", "guards[0].check"),
        # expressions
        (CHECK, "1 <", "guards[0].check"),
        (CHECK, "(" * 40 + "true" + ")" * 40, "guards[0].check"),
        (CHECK, "nobody == 1", "guards[0].check"),
        (CHECK, "option == 'a'", "guards[0].check"),
        (CHECK, "shout(1)", "guards[0].check"),
        (CHECK, "count() == 0", "guards[0].check"),
        (SET + ".value", "red", "effects[2].value"),
        (SET + ".value", "3", "effects[2].value"),
        (SET + ".value", "null", "effects[2].value"),
        ("public_state_view.holder", "player_id", "public_state_view.holder"),
        # attributes
        (CHECK, "card.colour == 'x'", "guards[0].check"),
        (CHECK, "top_card.colour == 'x'", "guards[0].check"),
        (CHECK, "all_equal(cards, 'colour')", "guards[0].check"),
        (CHECK, "any_card(cards, 'colour', 'x')", "guards[0].check"),
        (CHECK, "player.hand == []", "guards[0].check"),
        (CHECK, "params.m == 1", "guards[0].check"),
        # result types
        (CHECK, "count(cards)", "guards[0].check"),
        (CHECK, "vars", "guards[0].check"),
        (SET + ".value", "hand", "effects[2].value"),
        (EFFECT, do("set_turn", player="player"), "effects[0].player"),
        (EFFECT, do("set_turn", player=None), "effects[0].player"),
        (EFFECT, do("move_cards", cards="top_card"), "effects[0].cards"),
        (EFFECT, do("advance_turn", count="player_id"), "effects[0].count"),
    ],
)
def test_a_fault_is_rejected_with_its_path(where, value, path):
    with pytest.raises(InvalidConfigError) as caught:
        validate_rules(config(changed(where, value)))
    assert path in str(caught.value)


def test_an_expression_error_keeps_the_column_and_the_cause():
    with pytest.raises(InvalidConfigError) as caught:
        validate_rules(config(changed(CHECK, "true and nobody")))
    assert "column 10" in str(caught.value)
    assert isinstance(caught.value.__cause__, InterpreterError)


def test_results_not_known_at_load_pass():
    for value in ("vars.holder", "first(hand)", "vars.holder ?? first(players)"):
        validate_rules(config(changed(SET + ".value", value)))


def test_the_interpreter_checks_the_rules_when_built():
    with pytest.raises(InvalidConfigError):
        RuleInterpreter(config(changed("actions", {})))


def nested(levels, branch="then"):
    """A setup with *levels* ``if`` effects inside each other."""
    effects = []
    for _ in range(levels):
        effects = [{"if": True, "then": [], "else": [], branch: effects}]
    return {"actions": {"go": {"effects": []}}, "setup": effects}


@pytest.mark.parametrize("branch", ["then", "else"])
def test_32_if_levels_pass_and_33_are_rejected_with_the_path(branch):
    validate_rules(config(nested(32, branch)))
    with pytest.raises(InvalidConfigError) as caught:
        validate_rules(config(nested(33, branch)))
    assert "rules.setup[0]" + f".{branch}[0]" * 32 in str(caught.value)


def test_very_deep_nesting_is_rejected_without_a_recursion_error():
    loaded = config(None)
    # GameConfig can't freeze rules this deep, so hand them straight to the checker.
    object.__setattr__(loaded, "rules", nested(400))
    with pytest.raises(InvalidConfigError):
        validate_rules(loaded)

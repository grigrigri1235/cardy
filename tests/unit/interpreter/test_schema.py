import copy

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.interpreter import RuleInterpreter, validate_rules
from cardy.interpreter.errors import InterpreterError

GOOD = {
    "orderings": {"sizes": ["1", "2"]},
    "initial_vars": {"holder": None},
    "turn_order": {"skip_tagged": "out"},
    "setup": {"effects": [{"do": "set_var", "name": "holder", "value": None}]},
    "actions": {
        "play": {
            "label": "Play",
            "min_cards": 1,
            "max_cards": 1,
            "past_tense": "played",
            "params_schema": {
                "n": {"type": "integer", "min": 1, "max": 3, "default": 2},
                "c": {"type": "option", "options": [{"value": "a", "label": "A"}]},
            },
            "validate": [
                {"when": "in_ordering('sizes', card.size) and params.n > 0", "error_message": "No."}
            ],
            "effects": [
                {"do": "move_cards"},
                {"if": "card.size == '2'", "then": [{"do": "repeat_turn"}], "else": []},
                {"do": "set_var", "name": "holder", "value": "player.id"},
            ],
        }
    },
    "choices": {
        "pick": {
            "prompt": "Pick",
            "options": ["a"],
            "on_resolve": [{"do": "set_var", "name": "holder", "value": "choice"}],
            "on_cancel": [{"do": "add_player_tag", "player": "player.id", "tag": "out"}],
        }
    },
    "triggers": {
        "on_player_removed": [
            {"do": "set_turn", "player": "next_player_id(removed_player_id)"}
        ]
    },
    "public_state_view": [
        {"key": "holder", "label": "Holder", "value": "player_name(vars.holder)"}
    ],
}


def config(rules):
    return GameConfig(
        deck_size=4,
        initial_hand_size=1,
        min_players=2,
        max_players=2,
        deck={"groups": [{"cartesian": {"size": ["1", "2"]}, "copies": 2}]},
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
CHECK = f"{PLAY}.validate.0.when"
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
        ("actions.choose", {"effects": [], "past_tense": "chose"}, "rules.actions.choose"),
        ("orderings.sizes", [], "rules.orderings.sizes"),
        ("orderings.sizes", ["1", "1"], "rules.orderings.sizes"),
        ("initial_vars.holder", [], "rules.initial_vars.holder"),
        ("initial_vars.a b", 1, "rules.initial_vars.a b"),
        ("turn_order.other", 1, "rules.turn_order.other"),
        ("setup", {}, "rules.setup"),
        ("setup", [], "rules.setup"),
        ("triggers.on_win", [], "rules.triggers.on_win"),
        (f"{PLAY}.effects", ..., "rules.actions.play.effects"),
        (f"{PLAY}.label", "", "rules.actions.play.label"),
        (f"{PLAY}.min_cards", 2, "rules.actions.play.min_cards"),
        (f"{PLAY}.max_cards", True, "rules.actions.play.max_cards"),
        (f"{PLAY}.counts_as_turn", 1, "rules.actions.play.counts_as_turn"),
        (f"{PLAY}.validate.0.error_message", ..., "validate[0].error_message"),
        (f"{PLAY}.validate.0.error_type", "OTHER", "validate[0].error_type"),
        (f"{PLAY}.params_schema.card_ids", {"type": "string"}, "params_schema.card_ids"),
        (f"{PLAY}.params_schema.n.type", "float", "params_schema.n.type"),
        (f"{PLAY}.params_schema.n.default", True, "params_schema.n.default"),
        (f"{PLAY}.params_schema.n.min", 4, "params_schema.n.min"),
        (f"{PLAY}.params_schema.c.options", ..., "params_schema.c.options"),
        ("choices.pick.prompt", ..., "rules.choices.pick.prompt"),
        ("choices.pick.options", [], "rules.choices.pick.options"),
        ("choices.pick.options.0", {"value": "a"}, "options"),
        # effects
        (EFFECT, do("fly"), "effects[0].do"),
        (EFFECT, {}, "effects[0].do"),
        (EFFECT, do("move_cards", cards_="cards"), "effects[0].cards_"),
        (EFFECT, do("add_player_tag", player="player.id"), "effects[0].tag"),
        (EFFECT, do("clear_pile", pile="hand"), "effects[0].pile"),
        (EFFECT, do("move_cards", to="hand"), "effects[0].to"),
        (EFFECT, do("advance_turn", steps=0), "effects[0].steps"),
        (EFFECT, do("advance_turn", steps=1.5), "effects[0].steps"),
        (EFFECT, {"if": "true"}, "effects[0].then"),
        ("setup.effects.0", do("repeat_turn"), "rules.setup.effects[0].do"),
        ("setup.effects.0", do("move_cards", **{"from": "deck"}), "rules.setup.effects[0].cards"),
        ("choices.pick.on_resolve.0", do("move_cards"), "on_resolve[0].cards"),
        ("choices.pick.on_cancel.0", do("set_turn", player="player.id"), "on_cancel[0].do"),
        (REMOVED, do("repeat_turn"), "on_player_removed[0].do"),
        # references
        (SET + ".name", "nobody", "effects[2].name"),
        (CHECK, "vars.nobody == null", "validate[0].when"),
        (CHECK, "in_ordering('nope', card.size)", "validate[0].when"),
        (CHECK, "in_ordering(vars.holder, card.size)", "validate[0].when"),
        # expressions
        (CHECK, "1 <", "validate[0].when"),
        (CHECK, "(" * 40 + "true" + ")" * 40, "validate[0].when"),
        (CHECK, "nobody == 1", "validate[0].when"),
        (CHECK, "choice == 'a'", "validate[0].when"),
        (CHECK, "shout(1)", "validate[0].when"),
        (CHECK, "count() == 0", "validate[0].when"),
        (SET + ".value", "red", "effects[2].value"),
        ("public_state_view.0.value", "player.id", "public_state_view[0].value"),
        # attributes
        (CHECK, "card.colour == 'x'", "validate[0].when"),
        (CHECK, "top_card.colour == 'x'", "validate[0].when"),
        (CHECK, "all_equal(cards, 'colour')", "validate[0].when"),
        (CHECK, "any_card(cards, 'colour', 'x')", "validate[0].when"),
        (CHECK, "player.hand == []", "validate[0].when"),
        (CHECK, "params.m == 1", "validate[0].when"),
        # result types
        (CHECK, "count(cards)", "validate[0].when"),
        (CHECK, "vars", "validate[0].when"),
        (SET + ".value", "hand", "effects[2].value"),
        (EFFECT, do("set_turn", player="player"), "effects[0].player"),
        (EFFECT, do("set_turn", player=None), "effects[0].player"),
        (EFFECT, do("move_cards", cards="top_card"), "effects[0].cards"),
        (EFFECT, do("advance_turn", steps="player.id"), "effects[0].steps"),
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
    for value in ("vars.holder", "first(hand)", "vars.holder ?? first(players)", "3", "null"):
        validate_rules(config(changed(SET + ".value", value)))


def test_the_interpreter_checks_the_rules_when_built():
    with pytest.raises(InvalidConfigError):
        RuleInterpreter(config(changed("actions", {})))


def nested(levels, branch="then"):
    """A setup with *levels* ``if`` effects inside each other."""
    effects = []
    for _ in range(levels):
        effects = [{"if": True, "then": [], "else": [], branch: effects}]
    return {"actions": {"go": {"effects": [], "past_tense": "went"}}, "setup": {"effects": effects}}


@pytest.mark.parametrize("branch", ["then", "else"])
def test_32_if_levels_pass_and_33_are_rejected_with_the_path(branch):
    validate_rules(config(nested(32, branch)))
    with pytest.raises(InvalidConfigError) as caught:
        validate_rules(config(nested(33, branch)))
    assert "rules.setup.effects[0]" + f".{branch}[0]" * 32 in str(caught.value)


def test_very_deep_nesting_is_rejected_without_a_recursion_error():
    loaded = config(None)
    # GameConfig can't freeze rules this deep, so hand them straight to the checker.
    object.__setattr__(loaded, "rules", nested(400))
    with pytest.raises(InvalidConfigError):
        validate_rules(loaded)

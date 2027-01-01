"""The interpreter takes the rule language of the design document, no older one."""

import copy

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import InvalidConfigError
from cardy.engine.model import Card, Deck, GameState, Hand, Player, Table
from cardy.interpreter import RuleInterpreter, validate_rules
from cardy.interpreter.errors import ExpressionEvalError
from cardy.interpreter.primitives import DEFAULT_RULESET

RULES = {
    "orderings": {"sizes": ["1", "2"]},
    "initial_vars": {"holder": None},
    "turn_order": {"skip_tagged": "out"},
    "setup": {"effects": [{"do": "set_var", "name": "holder", "value": "null"}]},
    "actions": {
        "play": {
            "kind": "card_selection",
            "style": "primary",
            "past_tense": "played",
            "min_cards": 1,
            "max_cards": 1,
            "validate": [
                {
                    "when": "in_ordering('sizes', card.size)"
                    " and order_index('sizes', card.size) >= 0",
                    "error_type": "invalid_card",
                    "error_message": "No.",
                }
            ],
            "effects": [
                {"do": "move_cards"},
                {"do": "set_var", "name": "holder", "value": "player.id"},
                {"do": "repeat_turn", "if": "card.size == '2'"},
                {"do": "advance_turn", "steps": 2},
                {"do": "request_choice", "choice_id": "pick"},
            ],
        }
    },
    "choices": {
        "pick": {
            "prompt": "Pick",
            "options": ["red", "blue"],
            "on_resolve": [{"do": "set_var", "name": "holder", "value": "choice"}],
            "on_cancel": [{"do": "add_player_tag", "player": "player.id", "tag": "out"}],
        }
    },
    "triggers": {
        "on_player_removed": [
            {"do": "set_turn", "player": "next_player_id(removed_player_id)"},
            {"do": "set_var", "name": "holder", "value": "removed_player.id"},
        ]
    },
    "public_state_view": [
        {"key": "holder", "label": "Holder", "value": "player_name(vars.holder)"}
    ],
}

PLAY = "rules.actions.play"
GUARD = f"{PLAY}.validate[0]"
PICK = "rules.choices.pick"


def config(rules, **more):
    return GameConfig(
        deck_size=4,
        initial_hand_size=1,
        min_players=2,
        max_players=2,
        deck=[{"size": "1"}, {"size": "2"}] * 2,
        rules=rules,
        **more,
    )


def changed(path, value):
    """RULES with the entry at *path* set to *value* (``...`` deletes it)."""
    rules = copy.deepcopy(RULES)
    keys = path.removeprefix("rules.").replace("[", ".").replace("]", "").split(".")
    *parents, last = [int(k) if k.isdigit() else k for k in keys]
    target = rules
    for key in parents:
        target = target[key]
    if value is ...:
        del target[last]
    else:
        target[last] = value
    return rules


def refused(rules, path):
    with pytest.raises(InvalidConfigError) as caught:
        validate_rules(config(rules))
    assert path in str(caught.value)


def test_the_documented_forms_load():
    assert validate_rules(config(RULES)) is None


@pytest.mark.parametrize(
    "path, value, reported",
    [
        # 3, 4, 5
        ("rules.vars", {"holder": None}, "rules.vars"),
        ("rules.turn", {"skip_tagged": "out"}, "rules.turn"),
        ("rules.setup", [], "rules.setup"),
        ("rules.setup", {}, "rules.setup.effects"),
        ("rules.setup.extra", 1, "rules.setup.extra"),
        # 6, 7, 8
        (f"{PLAY}.kind", "other", f"{PLAY}.kind"),
        (f"{PLAY}.kind", "simple", f"{PLAY}.max_cards"),
        (f"{PLAY}.style", "bold", f"{PLAY}.style"),
        (f"{PLAY}.past_tense", ..., f"{PLAY}.past_tense"),
        (f"{PLAY}.past_tense", " ", f"{PLAY}.past_tense"),
        # 9, 10, 11, 12
        (f"{PLAY}.guards", [], f"{PLAY}.guards"),
        (f"{GUARD}.check", "true", f"{GUARD}.check"),
        (f"{GUARD}.when", ..., f"{GUARD}.when"),
        (f"{GUARD}.when", "null", f"{GUARD}.when"),
        (f"{GUARD}.error", "INVALID_CARD", f"{GUARD}.error"),
        (f"{GUARD}.error_type", "INVALID_CARD", f"{GUARD}.error_type"),
        (f"{GUARD}.message", "No.", f"{GUARD}.message"),
        (f"{GUARD}.error_message", ..., f"{GUARD}.error_message"),
        # 13
        (f"{GUARD}.when", "in_ordering(card.size, 'sizes')", f"{GUARD}.when"),
        (f"{GUARD}.when", "order_index(card.size, 'sizes') == 0", f"{GUARD}.when"),
        # 14
        (f"{PLAY}.effects[1].value", "player.player_id", f"{PLAY}.effects[1].value"),
        (f"{PLAY}.effects[1].value", "player_id", f"{PLAY}.effects[1].value"),
        (
            "rules.triggers.on_player_removed[1].value",
            "removed_player.player_id",
            "rules.triggers.on_player_removed[1].value",
        ),
        # 15
        (f"{PLAY}.effects[3].steps", "null", f"{PLAY}.effects[3].steps"),
        (f"{PLAY}.effects[3].steps", "true", f"{PLAY}.effects[3].steps"),
        (f"{PLAY}.effects[3].steps", "0", f"{PLAY}.effects[3].steps"),
        # 16
        (f"{PLAY}.effects[2].then", [], f"{PLAY}.effects[2].then"),
        (f"{PLAY}.effects[2].else", [], f"{PLAY}.effects[2].else"),
        (f"{PLAY}.effects[2].if", "1", f"{PLAY}.effects[2].if"),
        (f"{PLAY}.effects[2]", {"if": "true"}, f"{PLAY}.effects[2].then"),
        # 17, 18, 19
        (f"{PICK}.effects", [], f"{PICK}.effects"),
        (f"{PICK}.on_resolve", ..., f"{PICK}.on_resolve"),
        (f"{PICK}.options", [{"value": "red"}], f"{PICK}.options[0]"),
        (f"{PICK}.options", ["red", "red"], f"{PICK}.options[1]"),
        (f"{PICK}.options", [], f"{PICK}.options"),
        (f"{PICK}.on_resolve[0].value", "option", f"{PICK}.on_resolve[0].value"),
        (f"{PICK}.on_cancel[0].player", "choice", f"{PICK}.on_cancel[0].player"),
        # 20
        ("rules.public_state_view", {"holder": "1"}, "rules.public_state_view"),
        ("rules.public_state_view[0].label", ..., "rules.public_state_view[0].label"),
        ("rules.public_state_view[0].key", "", "rules.public_state_view[0].key"),
        (
            "rules.public_state_view",
            [{"key": "a", "label": "A", "value": 1}] * 2,
            "rules.public_state_view[1].key",
        ),
        # 21
        (f"{PLAY}.effects[3].count", 2, f"{PLAY}.effects[3].count"),
    ],
)
def test_an_old_form_or_a_mistake_is_refused_with_its_path(path, value, reported):
    refused(changed(path, value), reported)


@pytest.mark.parametrize(
    "path, value",
    [
        (f"{PLAY}.effects[3].steps", "player.id"),
        (f"{PLAY}.effects[3].steps", "player.username"),
        (f"{PLAY}.effects[3].steps", "player.tags"),
        (f"{PLAY}.effects[3].steps", "card.size"),
        (f"{PLAY}.effects[3].steps", "top_card.card_id"),
        (f"{PLAY}.effects[0].cards", "player.id"),
        (f"{PLAY}.effects[2].if", "player.id"),
        (f"{GUARD}.when", "player.hand_size"),
        ("rules.triggers.on_player_removed[0].player", "removed_player.hand_size"),
    ],
)
def test_a_player_or_card_field_of_the_wrong_type_is_refused(path, value):
    refused(changed(path, value), path)


@pytest.mark.parametrize(
    "kind, fits", [("integer", True), ("string", False), ("boolean", False)]
)
def test_a_parameter_has_the_type_its_schema_gives(kind, fits):
    rules = changed(f"{PLAY}.effects[3].steps", "params.n")
    rules["actions"]["play"]["params_schema"] = {"n": {"type": kind}}
    if fits:
        assert validate_rules(config(rules)) is None
    else:
        refused(rules, f"{PLAY}.effects[3].steps")


def test_kind_can_be_left_out():
    assert validate_rules(config(changed(f"{PLAY}.kind", ...))) is None
    rules = changed(f"{PLAY}.kind", "card_selection")
    del rules["actions"]["play"]["max_cards"], rules["actions"]["play"]["min_cards"]
    refused(rules, f"{PLAY}.max_cards")


def test_the_default_rules_are_in_the_new_form():
    play = DEFAULT_RULESET["actions"]["play"]
    assert (play["kind"], play["style"], play["past_tense"], play["label"]) == (
        "card_selection",
        "primary",
        "played",
        "Play Card",
    )
    assert validate_rules(config(DEFAULT_RULESET)) is None


def state():
    players = (
        Player("p1", "Ann", Hand((Card("c1", {"size": "1"}),))),
        Player("p2", "Bo", Hand((Card("c2", {"size": "2"}),))),
    )
    return GameState(
        phase=GamePhase.PLAYING,
        config=config(RULES),
        players=players,
        deck=Deck(()),
        table=Table(()),
        active_player_id="p1",
        vars={"holder": "p2"},
    )


def run(effects, **kwargs):
    kwargs.setdefault("names", {"player_id": "p1"})
    return RuleInterpreter(config(RULES)).run(effects, state(), path="e", **kwargs)


def test_player_has_an_id_and_the_actor_name_is_hidden():
    interpreter = RuleInterpreter(config(RULES))
    names = {"player_id": "p1"}
    assert interpreter.evaluate("player.id", state(), names=names) == "p1"
    for old in ("player_id", "player.player_id"):
        with pytest.raises(ExpressionEvalError):
            interpreter.evaluate(old, state(), names=names)


def test_a_card_moves_from_the_hand_of_player_id():
    result = run([{"do": "move_cards", "cards": "hand"}])
    assert [card.card_id for card in result.state.table.cards] == ["c1"]


@pytest.mark.parametrize("text, value", [("null", None), ("true", True), ("3", 3)])
def test_a_string_argument_is_an_expression(text, value):
    result = run([{"do": "set_var", "name": "holder", "value": text}])
    assert result.state.vars["holder"] is value


def test_an_if_beside_do_sees_earlier_effects_and_counts_as_a_step():
    effects = [
        {"do": "set_var", "name": "holder", "value": None},
        # Skipped, so its bad argument is never evaluated.
        {"do": "set_turn", "player": "vars.holder", "if": "vars.holder != null"},
        {"do": "reverse_direction", "if": "vars.holder == null"},
    ]
    result = run(effects)
    assert (result.state.turn_direction, result.plan, result.steps) == (-1, None, 3)
    with pytest.raises(ExpressionEvalError) as caught:
        run([{"do": "repeat_turn", "if": "vars.holder"}])
    assert caught.value.path == "e[0].if"


def test_options_are_strings_with_the_accent_of_the_card_display():
    display = {"accent_attr": "size", "accent_colors": {"red": "#ff0000"}}
    interpreter = RuleInterpreter(config(RULES, card_display=display))
    result = interpreter.run(
        [{"do": "request_choice", "choice_id": "pick"}],
        state(),
        names={"player_id": "p1"},
    )
    choice = result.state.pending_choice
    assert choice.player_id == "p1"
    assert [(o.value, o.label, o.accent_hex) for o in choice.options] == [
        ("red", "red", "#ff0000"),
        ("blue", "blue", None),
    ]


def test_advance_turn_takes_steps_and_the_skip_tag_of_turn_order():
    interpreter = RuleInterpreter(config(RULES))
    assert interpreter.default_plan().skip_tagged == "out"
    plan = run([{"do": "advance_turn", "steps": 2}]).plan
    assert (plan.steps, plan.skip_tagged) == (2, "out")


def test_the_chosen_option_is_named_choice():
    names = {"player_id": "p1", "choice": "red"}
    effects = RULES["choices"]["pick"]["on_resolve"]
    assert run(effects, names=names).state.vars["holder"] == "red"

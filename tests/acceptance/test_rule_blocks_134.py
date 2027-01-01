"""Acceptance tests for #134: Wave 1 rule blocks, the runner, and bad rule files.

The made-up game: 12 cards (kind red/blue, power 1-6), 3 cards a hand.
Each game is written to a JSON file and played through ``make_engine``.
New names are imported inside functions, so a missing one fails only its tests.
"""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Mapping

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction
from cardy.contracts.errors import InvalidConfigError
from cardy.engine.adapter import make_engine

WAVE_1 = {
    "move_cards", "clear_pile", "set_var", "add_player_tag", "remove_player_tag",
    "clear_all_player_tags", "repeat_turn", "set_turn", "advance_turn",
}
WAVE_2 = {
    "deal_to_pile", "draw_cards", "recycle_pile", "skip_turns",
    "reverse_direction", "request_choice", "clear_choice",
}
DECK = [{"kind": k, "power": str(p)} for k in ("red", "blue") for p in range(1, 7)]
PLAYERS = [("p1", "Ann"), ("p2", "Ben"), ("p3", "Cat")]
NEXT = "next_player_id(player.id)"


def do(primitive, **args):
    return {"do": primitive, **args}


def tag(player, name="out"):
    return do("add_player_tag", player=player, tag=name)


def action(*effects, **extra):
    return {"effects": list(effects), "past_tense": "went", **extra}


def card_action(*effects, most=1):
    return action(*effects, min_cards=1, max_cards=most)


def game_file(tmp_path, rules):
    data = {
        "game_name": "sparks", "deck_size": 12, "initial_hand_size": 3,
        "min_players": 2, "max_players": 4, "shuffle_seed": 7, "deck": DECK,
    }
    if rules is not None:
        data["rules"] = rules
    path = tmp_path / "sparks.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def load(tmp_path, rules):
    return GameConfig.from_json_file(game_file(tmp_path, rules))


def start(tmp_path, actions, players=3, **rules):
    engine = make_engine(load(tmp_path, {"actions": actions, **rules}))
    engine.start_game(PLAYERS[:players])
    return engine


def act(engine, action_type="go", **payload):
    who = engine.get_state().active_player_id
    engine.handle_action(GameAction(who, action_type, payload))
    return engine.get_state()


def hand(state, player_id):
    player = next(p for p in state.players if p.player_id == player_id)
    return [c.card_id for c in player.hand.cards]


def ids(cards):
    return [c.card_id for c in cards]


def tags(state):
    return {p.player_id: tuple(p.tags) for p in state.players}


def field(state, name):
    return next(f["value"] for f in state.public_state["fields"] if f["key"] == name)


def view(**values):
    return [{"key": k, "label": k, "value": v} for k, v in values.items()]


def plain(value):
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


# --- registry, TurnPlan, default rules ---------------------------------------


def test_registry_holds_the_nine_wave_1_blocks_and_no_unknown_name():
    from cardy.interpreter.primitives import PRIMITIVE_REGISTRY

    names = set(PRIMITIVE_REGISTRY)
    assert WAVE_1 <= names, f"missing blocks: {sorted(WAVE_1 - names)}"
    assert names <= WAVE_1 | WAVE_2, f"unknown blocks: {sorted(names - WAVE_1 - WAVE_2)}"


def test_turn_plan_defaults_to_one_step_forward_and_is_frozen():
    from cardy.interpreter.primitives import TurnPlan

    plan = TurnPlan()
    assert (plan.mode, plan.steps, plan.skip_tagged, plan.target) == ("advance", 1, None, None)
    with pytest.raises(AttributeError):
        plan.steps = 2


def test_default_ruleset_is_the_one_card_play():
    from cardy.interpreter.primitives import DEFAULT_RULESET

    rules = plain(DEFAULT_RULESET)
    # Players see "Play Card", whether the label is written out or left to default.
    assert rules["actions"]["play"].pop("label", "Play Card") == "Play Card"
    assert rules == {"actions": {"play": {
        "kind": "card_selection", "style": "primary", "past_tense": "played",
        "min_cards": 1, "max_cards": 1, "effects": [{"do": "move_cards"}]}}}


def test_game_file_without_rules_plays_one_card_and_passes_the_turn(tmp_path):
    engine = make_engine(load(tmp_path, None))
    engine.start_game(PLAYERS)
    card = hand(engine.get_state(), "p1")[0]
    state = act(engine, "play", card_ids=[card])
    assert ids(state.table.cards) == [card]
    assert card not in hand(state, "p1")
    assert state.active_player_id == "p2"


# --- move_cards, clear_pile --------------------------------------------------


def test_move_cards_defaults_to_the_chosen_card_from_hand_to_table(tmp_path):
    engine = start(tmp_path, {"go": card_action(do("move_cards"))})
    before = hand(engine.get_state(), "p1")
    state = act(engine, card_ids=[before[1]])
    assert ids(state.table.cards) == [before[1]]
    assert hand(state, "p1") == [before[0], before[2]]


def test_move_cards_keeps_order_and_can_move_table_cards_to_another_hand(tmp_path):
    engine = start(tmp_path, {
        "go": card_action(do("move_cards"), most=2),
        "take": action(do("move_cards", cards="table", **{"from": "table"},
                          to="hand", player=NEXT)),
    })
    mine = hand(engine.get_state(), "p1")
    state = act(engine, card_ids=[mine[2], mine[0]])
    assert ids(state.table.cards) == [mine[2], mine[0]]
    theirs = hand(state, "p3")
    state = act(engine, "take")  # p2 takes; the cards go to p3
    assert ids(state.table.cards) == []
    assert hand(state, "p3") == theirs + [mine[2], mine[0]]


def test_move_cards_of_a_card_not_in_the_pile_fails_and_changes_nothing(tmp_path):
    from cardy.interpreter.errors import EffectError

    engine = start(tmp_path, {"go": card_action(
        tag("player.id"), do("move_cards", **{"from": "table"}, to="deck"))})
    before = engine.get_state()
    with pytest.raises(EffectError):
        act(engine, card_ids=[hand(before, "p1")[0]])
    assert engine.get_state() is before


def test_clear_pile_table_removes_the_cards_from_the_game(tmp_path):
    engine = start(tmp_path, {"go": card_action(
        do("move_cards"), do("clear_pile", pile="table"))})
    before = engine.get_state()
    card = hand(before, "p1")[0]
    state = act(engine, card_ids=[card])
    assert ids(state.table.cards) == []
    assert ids(state.deck.cards) == ids(before.deck.cards)
    assert card not in hand(state, "p1")


def test_clear_pile_deck_empties_the_draw_pile_even_twice(tmp_path):
    clear = do("clear_pile", pile="deck")
    engine = start(tmp_path, {"go": action(clear, clear)})
    assert len(engine.get_state().deck.cards) == 3
    assert ids(act(engine).deck.cards) == []


# --- set_var and expressions -------------------------------------------------


def test_set_var_stores_the_value_of_an_expression(tmp_path):
    engine = start(
        tmp_path, {"go": action(do("set_var", name="holder", value="player.id"))},
        initial_vars={"holder": None}, public_state_view=view(holder="vars.holder"))
    assert field(engine.get_state(), "holder") is None
    state = act(engine)
    assert field(state, "holder") == "p1"
    assert state.vars["holder"] == "p1"


def test_set_var_takes_quoted_text_json_values_and_sees_earlier_effects(tmp_path):
    names = ("text", "number", "flag", "empty", "copy")
    engine = start(
        tmp_path,
        {"go": action(
            do("set_var", name="text", value="'red'"),
            do("set_var", name="number", value=-1),
            do("set_var", name="flag", value=False),
            do("set_var", name="empty", value=None),
            do("set_var", name="copy", value="vars.text"))},
        initial_vars={"text": None, "number": 0, "flag": True, "empty": "full", "copy": None},
        public_state_view=view(**{n: f"vars.{n}" for n in names}))
    state = act(engine)
    assert [field(state, n) for n in names] == ["red", -1, False, None, "red"]


@pytest.mark.parametrize("power_limit, expected", [("7", "low"), ("0", "high")])
def test_if_runs_then_or_else(tmp_path, power_limit, expected):
    engine = start(
        tmp_path,
        {"go": card_action({
            "if": f"order_index('powers', card.power) < {power_limit}",
            "then": [do("set_var", name="seen", value="'low'")],
            "else": [do("set_var", name="seen", value="'high'")]})},
        orderings={"powers": ["1", "2", "3", "4", "5", "6"]},
        initial_vars={"seen": None}, public_state_view=view(seen="vars.seen"))
    state = act(engine, card_ids=[hand(engine.get_state(), "p1")[0]])
    assert field(state, "seen") == expected


# --- player tags -------------------------------------------------------------


def test_add_player_tag_tags_only_that_player(tmp_path):
    engine = start(tmp_path, {"go": action(tag(NEXT))})
    assert tags(act(engine)) == {"p1": (), "p2": ("out",), "p3": ()}


def test_add_player_tag_twice_keeps_one_copy_in_the_order_added(tmp_path):
    engine = start(tmp_path, {"go": action(
        tag("player.id", "b"), tag("player.id", "a"), tag("player.id", "b"))})
    assert tags(act(engine))["p1"] == ("b", "a")


@pytest.mark.parametrize("who", ["'nobody'", None])
def test_add_player_tag_for_an_unknown_or_null_player_fails(tmp_path, who):
    from cardy.interpreter.errors import EffectError

    # "vars.who" holds the bad id, so the file itself is valid.
    engine = start(tmp_path, {"go": action(tag("vars.who"))},
                   initial_vars={"who": who.strip("'") if who else None})
    before = engine.get_state()
    with pytest.raises(EffectError):
        act(engine)
    assert engine.get_state() is before


def test_remove_player_tag_removes_one_tag_from_one_player(tmp_path):
    engine = start(tmp_path, {"go": action(
        tag("player.id", "a"), tag("player.id", "b"), tag(NEXT, "a"),
        do("remove_player_tag", player="player.id", tag="a"))})
    assert tags(act(engine)) == {"p1": ("b",), "p2": ("a",), "p3": ()}


def test_remove_player_tag_that_is_not_there_changes_nothing(tmp_path):
    engine = start(tmp_path, {"go": action(
        tag("player.id", "a"), do("remove_player_tag", player="player.id", tag="z"))})
    assert tags(act(engine))["p1"] == ("a",)


@pytest.mark.parametrize("args, left", [({"tag": "a"}, ("b",)), ({}, ())])
def test_clear_all_player_tags_removes_one_tag_or_all_from_everyone(tmp_path, args, left):
    engine = start(tmp_path, {"go": action(
        tag("player.id", "a"), tag("player.id", "b"), tag(NEXT, "a"), tag(NEXT, "b"),
        do("clear_all_player_tags", **args))})
    assert tags(act(engine)) == {"p1": left, "p2": left, "p3": ()}


# --- turn blocks -------------------------------------------------------------


def test_repeat_turn_keeps_the_same_player(tmp_path):
    engine = start(tmp_path, {"go": action(do("repeat_turn"))})
    state = act(engine)
    assert state.active_player_id == "p1"
    assert state.turn_number == 1


def test_last_turn_block_wins(tmp_path):
    engine = start(tmp_path, {
        "go": action(do("set_turn", player="'p3'"), do("repeat_turn")),
        "jump": action(do("repeat_turn"), do("set_turn", player="'p3'")),
    })
    assert act(engine).active_player_id == "p1"
    assert act(engine, "jump").active_player_id == "p3"


def test_set_turn_goes_to_the_named_player(tmp_path):
    engine = start(tmp_path, {"go": action(
        do("set_turn", player="params.who"),
    ) | {"params_schema": {"who": {"type": "string"}}}})
    assert act(engine, who="p3").active_player_id == "p3"


def test_set_turn_reads_its_player_at_once(tmp_path):
    engine = start(
        tmp_path, {"go": action(
            do("set_turn", player="vars.who"), do("set_var", name="who", value="'p2'"))},
        initial_vars={"who": "p3"})
    assert act(engine).active_player_id == "p3"


def test_set_turn_in_setup_picks_the_first_player(tmp_path):
    engine = start(tmp_path, {"go": action()}, setup={"effects": [do("set_turn", player="'p2'")]})
    assert engine.get_state().active_player_id == "p2"


@pytest.mark.parametrize("args, expected", [
    ({}, "p2"), ({"steps": 2}, "p3"), ({"steps": 3}, "p1"), ({"steps": "player_count"}, "p1"),
])
def test_advance_turn_moves_count_seats_and_wraps(tmp_path, args, expected):
    engine = start(tmp_path, {"go": action(do("advance_turn", **args))})
    assert act(engine).active_player_id == expected


@pytest.mark.parametrize("rules, args", [
    ({"turn_order": {"skip_tagged": "out"}}, {}),
    ({}, {"skip_tagged": "out"}),
])
def test_advance_turn_does_not_count_tagged_seats(tmp_path, rules, args):
    engine = start(tmp_path, {"go": action(tag(NEXT), do("advance_turn", **args))}, **rules)
    assert act(engine).active_player_id == "p3"


def test_advance_turn_ignores_tags_when_every_seat_has_one(tmp_path):
    everyone = [tag(f"'{pid}'") for pid, _ in PLAYERS]
    engine = start(tmp_path, {"go": action(*everyone, do("advance_turn"))},
                   turn_order={"skip_tagged": "out"})
    assert act(engine).active_player_id == "p2"


# --- blocks in the player-left trigger ---------------------------------------


@pytest.mark.parametrize("turn_block, expected", [
    (do("set_turn", player="'p3'"), "p3"),
    (do("advance_turn"), "p3"),
])
def test_player_removed_trigger_runs_and_moves_the_turn(tmp_path, turn_block, expected):
    # p1 leaves, p2 becomes active, then the trigger moves the turn on.
    engine = start(
        tmp_path, {"go": action()}, initial_vars={"gone": None},
        public_state_view=view(gone="vars.gone"),
        triggers={"on_player_removed": [
            do("set_var", name="gone", value="removed_player_id"), turn_block]})
    engine.remove_player("p1")
    state = engine.get_state()
    assert field(state, "gone") == "p1"
    assert state.active_player_id == expected


# --- the runner --------------------------------------------------------------


@pytest.mark.parametrize("effects", [
    [tag("player.id")] * 128,
    [{"if": "player_count > 0", "then": [tag("player.id")] * 127}],
])
def test_128_executed_effects_pass_on_every_call(tmp_path, effects):
    from cardy.interpreter.runtime import MAX_EFFECT_STEPS

    assert MAX_EFFECT_STEPS == 128
    engine = start(tmp_path, {"go": action(*effects)}, setup={"effects": [tag("'p1'")] * 128})
    act(engine)
    assert tags(act(engine))["p2"] == ("out",), "the count must restart on each call"


@pytest.mark.parametrize("effects", [
    [tag("player.id")] * 129,
    [{"if": "player_count > 0", "then": [tag("player.id")] * 128}],
])
def test_the_129th_effect_raises_and_changes_nothing(tmp_path, effects):
    from cardy.interpreter.errors import LimitExceededError

    engine = start(tmp_path, {"go": action(*effects)})
    before = engine.get_state()
    with pytest.raises(LimitExceededError):
        act(engine)
    assert engine.get_state() is before


def test_the_effect_limit_also_covers_start_game(tmp_path):
    from cardy.interpreter.errors import LimitExceededError

    config = load(tmp_path, {"actions": {"go": action()}, "setup": {"effects": [tag("'p1'")] * 129}})
    engine = make_engine(config)
    with pytest.raises(LimitExceededError):
        engine.start_game(PLAYERS)


def test_too_many_effects_on_removal_are_dropped_and_the_player_still_leaves(tmp_path):
    engine = start(tmp_path, {"go": action()},
                   triggers={"on_player_removed": [tag("'p2'")] * 129})
    engine.remove_player("p1")
    assert tags(engine.get_state()) == {"p2": (), "p3": ()}


def test_same_seed_and_actions_give_equal_states(tmp_path):
    def play():
        engine = start(tmp_path, {"go": card_action(do("move_cards"), tag("player.id"))})
        for _ in range(3):
            state = engine.get_state()
            act(engine, card_ids=[hand(state, state.active_player_id)[0]])
        return engine.get_state()

    assert play() == play()


def test_passed_interpreter_wins_and_a_failed_call_leaves_rng_and_state(tmp_path):
    from cardy.engine import rules, setup
    from cardy.interpreter.errors import EffectError
    from cardy.interpreter.runtime import RuleInterpreter

    own = load(tmp_path, {"actions": {"go": action()}})
    other = load(tmp_path, {"actions": {"go": action(
        tag("player.id"), do("move_cards", cards="hand", **{"from": "table"}, to="deck"))}})
    state = setup.start_game(setup.create_game(own), PLAYERS, random.Random(1))
    before = copy.deepcopy(state)
    rng = random.Random(5)
    rng_before = rng.getstate()
    with pytest.raises(EffectError):
        rules.handle_action(state, GameAction("p1", "go", {}),
                            interpreter=RuleInterpreter(other), rng=rng)
    assert state == before
    assert rng.getstate() == rng_before


# --- bad rule files ----------------------------------------------------------


def good_rules():
    return {
        "orderings": {"powers": ["1", "2", "3", "4", "5", "6"]},
        "initial_vars": {"holder": None},
        "setup": {"effects": []},
        "actions": {"play": card_action(do("move_cards"))},
        "choices": {"color": {"prompt": "Pick", "options": ["red"],
                              "on_resolve": [do("set_var", name="holder", value="choice")]}},
        "triggers": {"on_player_removed": []},
    }


def effect_case(effect):
    return (("actions", "play", "effects"), [effect], "rules.actions.play.effects[0]")


def value_case(expression):
    path, new, where = effect_case(do("set_var", name="holder", value=expression))
    return path, new, where + ".value"


def guard_case(expression):
    return (("actions", "play", "validate"), [{"when": expression, "error_message": "no"}],
            "rules.actions.play.validate[0].when")


BAD = {
    # unknown names
    "unknown block": effect_case(do("teleport_cards")),
    "unknown effect shape": effect_case({"run": "move_cards"}),
    "unknown top-level key": (("scoring",), {}, "scoring"),
    "unknown action key": (("actions", "play", "cost"), 1, "rules.actions.play"),
    "unknown function": value_case("shuffle_all(hand)"),
    "unknown name": value_case("winner"),
    "literal without inner quotes": value_case("red"),
    "name not available here": (("setup", "effects"), [do("set_var", name="holder", value="player.id")],
                                "rules.setup.effects[0].value"),
    "attribute no card has": guard_case("card.colour == 'red'"),
    "undeclared parameter": value_case("params.who"),
    # parameters
    "missing required argument": effect_case(do("set_var", name="holder")),
    "missing tag": effect_case(do("add_player_tag", player="player.id")),
    "extra argument": effect_case(do("repeat_turn", player="player.id")),
    "wrong JSON type": effect_case(do("add_player_tag", player="player.id", tag=5)),
    "count of zero": effect_case(do("advance_turn", steps=0)),
    "result is not a player": effect_case(do("set_turn", player=3)),
    "result is not a bool": guard_case("player_count"),
    "wrong argument count": value_case("count()"),
    "move from a pile to itself": effect_case(do("move_cards", to="hand")),
    "cards missing in a choice": (("choices", "color", "on_resolve"), [do("move_cards")],
                                  "rules.choices.color.on_resolve[0]"),
    "block not allowed in setup": (("setup", "effects"), [do("repeat_turn")], "rules.setup.effects[0]"),
    "block not allowed on removal": (("triggers", "on_player_removed"), [do("repeat_turn")],
                                     "rules.triggers.on_player_removed[0]"),
    # broken expressions
    "broken expression": value_case("player.id =="),
    "unclosed quote": value_case("'red"),
    "arithmetic": guard_case("player_count + 1 > 2"),
    # references
    "unknown zone in from": effect_case(do("move_cards", **{"from": "graveyard"})),
    "unknown zone in to": effect_case(do("move_cards", to="graveyard")),
    "unknown zone in clear_pile": effect_case(do("clear_pile", pile="graveyard")),
    "unknown trigger": (("triggers", "on_explode"), [], "rules.triggers"),
    "unknown choice": effect_case(do("request_choice", choice_id="shape")),
    "unknown ordering": guard_case("in_ordering('ranks', card.power)"),
    "undeclared variable set": effect_case(do("set_var", name="score", value=1)),
    "undeclared variable read": value_case("vars.score"),
    # whole-file shape
    "no actions": (("actions",), {}, "rules.actions"),
    "reserved action name": (("actions", "choose"), action(), "rules.actions"),
}


def broken(case):
    keys, new, where = BAD[case]
    rules = good_rules()
    node = rules
    for key in keys[:-1]:
        node = node[key]
    node[keys[-1]] = new
    return rules, where


def test_the_unbroken_game_loads(tmp_path):
    from cardy.interpreter.schema import validate_rules

    config = load(tmp_path, good_rules())
    validate_rules(config)
    make_engine(config)


@pytest.mark.parametrize("case", BAD)
def test_bad_rule_file_fails_at_load_and_names_the_place(tmp_path, case):
    rules, where = broken(case)
    config = load(tmp_path, rules)  # GameConfig does not look inside "rules"
    with pytest.raises(InvalidConfigError) as caught:
        make_engine(config)
    assert where in str(caught.value), f"{case}: the error must contain the path {where!r}"


@pytest.mark.parametrize("case", ["unknown block", "broken expression", "unknown zone in to"])
def test_validator_and_interpreter_reject_the_same_file(tmp_path, case):
    from cardy.interpreter.runtime import RuleInterpreter
    from cardy.interpreter.schema import validate_rules

    rules, where = broken(case)
    config = load(tmp_path, rules)
    for check in (validate_rules, RuleInterpreter):
        with pytest.raises(InvalidConfigError) as caught:
            check(config)
        assert where in str(caught.value)


def test_broken_expression_error_keeps_the_column_and_the_cause(tmp_path):
    from cardy.interpreter.errors import ExpressionSyntaxError

    rules, _ = broken("unclosed quote")
    config = load(tmp_path, rules)
    with pytest.raises(InvalidConfigError) as caught:
        make_engine(config)
    assert "column " in str(caught.value)
    assert isinstance(caught.value.__cause__, ExpressionSyntaxError)

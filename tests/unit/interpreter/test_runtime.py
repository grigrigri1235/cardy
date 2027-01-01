import random

import pytest

from cardy.contracts.config import GameConfig
from cardy.engine.model import Card, make_state
from cardy.interpreter import (
    EffectError,
    ExpressionEvalError,
    LimitExceededError,
    RuleInterpreter,
)
from cardy.interpreter.primitives import DEFAULT_RULESET, PRIMITIVE_REGISTRY, TurnPlan
from cardy.interpreter.runtime import MAX_EFFECT_STEPS

CARDS = tuple(Card(f"c{i}", {"v": str(i)}) for i in range(1, 7))
RULES = {
    "initial_vars": {"holder": None, "n": 0},
    "turn_order": {"skip_tagged": "out"},
    "actions": {"go": {"effects": [], "past_tense": "went"}},
}


def setup(rules=RULES, **fields):
    config = GameConfig(
        deck_size=12, initial_hand_size=2, min_players=2, max_players=4, rules=rules
    )
    fields.setdefault("players", [("p1", "Ann", CARDS[:3]), ("p2", "Bo", CARDS[3:4])])
    state = make_state(config=config, table=CARDS[4:5], deck=CARDS[5:], **fields)
    return RuleInterpreter(config), state


def run(*effects, names=None, rules=RULES, **fields):
    interpreter, state = setup(rules, **fields)
    names = {"player_id": "p1", "cards": (CARDS[1], CARDS[0])} if names is None else names
    return interpreter.run(effects, state, names=names)


def do(block, /, **args):
    return {"do": block, **args}


def ids(cards):
    return [card.card_id for card in cards]


def test_registry_has_the_blocks():
    assert set(PRIMITIVE_REGISTRY) == {
        "move_cards", "clear_pile", "set_var", "add_player_tag",
        "remove_player_tag", "clear_all_player_tags", "repeat_turn",
        "set_turn", "advance_turn", "deal_to_pile", "draw_cards", "recycle_pile",
        "skip_turns", "reverse_direction", "request_choice", "clear_choice",
    }


def test_blocks_describe_their_arguments():
    move = PRIMITIVE_REGISTRY["move_cards"].arguments
    assert {k: (a.kind, a.required, a.default) for k, a in move.items()} == {
        "cards": ("expr", False, "cards"),
        "from": ("name", False, "hand"),
        "to": ("name", False, "table"),
        "player": ("expr", False, "player.id"),
    }
    assert PRIMITIVE_REGISTRY["set_var"].arguments["value"].required
    assert "setup" not in PRIMITIVE_REGISTRY["advance_turn"].places


def test_move_cards_defaults_keep_order_and_leave_the_old_state():
    interpreter, state = setup()
    result = interpreter.run(
        (do("move_cards"),), state, names={"player_id": "p1", "cards": (CARDS[1], CARDS[0])}
    )
    assert ids(result.state.table.cards) == ["c5", "c2", "c1"]
    assert ids(result.state.players[0].hand.cards) == ["c3"]
    assert ids(state.table.cards) == ["c5"]


def test_move_cards_between_table_and_deck_needs_no_player():
    result = run(do("move_cards", cards="table", **{"from": "table", "to": "deck"}), names={})
    assert ids(result.state.deck.cards) == ["c6", "c5"]
    assert result.state.table.cards == ()


@pytest.mark.parametrize(
    "effect",
    [
        do("move_cards", cards="table"),
        do("move_cards", **{"from": "table"}),
        do("move_cards", player="'zz'"),
        do("move_cards", player=None),
        do("set_var", name="missing", value=1),
        do("set_var", name="n", value="players"),
        do("add_player_tag", player="'zz'", tag="a"),
        do("set_turn", player=None),
        do("advance_turn", steps=0),
        do("advance_turn", steps=True),
        do("nothing"),
        do("set_var", name="n"),
    ],
)
def test_a_block_that_cannot_do_its_job_raises(effect):
    with pytest.raises(EffectError):
        run(effect)


def test_clear_pile():
    result = run(do("clear_pile", pile="table"), do("clear_pile", pile="deck"))
    assert result.state.table.cards == result.state.deck.cards == ()


def test_each_effect_sees_the_ones_before_it():
    result = run(
        do("set_var", name="n", value="count(hand)"),
        do("move_cards"),
        do("set_var", name="holder", value="count(hand) == 1 and player.hand_size == 1"),
    )
    assert dict(result.state.vars) == {"n": 3, "holder": True}


def test_a_missing_variable_reads_as_its_start_value():
    assert run(do("set_var", name="holder", value="vars.n")).state.vars["holder"] == 0


def test_tags():
    result = run(
        do("add_player_tag", player="player.id", tag="a"),
        do("add_player_tag", player="player.id", tag="a"),
        do("add_player_tag", player="player.id", tag="b"),
        do("add_player_tag", player="'p2'", tag="a"),
        do("remove_player_tag", player="'p2'", tag="zz"),
    )
    assert [p.tags for p in result.state.players] == [("a", "b"), ("a",)]
    interpreter, _ = setup()
    one = interpreter.run((do("clear_all_player_tags", tag="a"),), result.state)
    assert [p.tags for p in one.state.players] == [("b",), ()]
    every = interpreter.run((do("clear_all_player_tags"),), result.state)
    assert [p.tags for p in every.state.players] == [(), ()]


def test_the_last_plan_wins():
    assert run(do("repeat_turn")).plan == TurnPlan("repeat")
    assert run(do("repeat_turn"), do("set_turn", player="'p2'")).plan == TurnPlan(
        "set", target="p2"
    )
    assert run(do("advance_turn")).plan == TurnPlan("advance", 1, "out")
    assert run(do("advance_turn", steps=2, skip_tagged="x")).plan == TurnPlan("advance", 2, "x")


def test_plan_is_passed_through_when_no_block_sets_one():
    interpreter, state = setup()
    assert interpreter.default_plan() == TurnPlan("advance", 1, "out")
    assert interpreter.run((), state).plan is None
    assert interpreter.run((), state, plan=TurnPlan("repeat")).plan == TurnPlan("repeat")


def test_if_takes_one_branch():
    effect = {
        "if": "card.v == '2'",
        "then": [do("set_var", name="n", value=1)],
        "else": [do("set_var", name="n", value=2)],
    }
    names = {"player_id": "p1", "card": CARDS[1]}
    assert run(effect, names=names).state.vars["n"] == 1
    names["card"] = CARDS[0]
    assert run(effect, names=names).state.vars["n"] == 2
    with pytest.raises(ExpressionEvalError):
        run({"if": "card.v", "then": []}, names=names)


def test_step_limit_counts_ifs_and_carries_across_calls():
    one = do("repeat_turn")
    assert run(*[one] * MAX_EFFECT_STEPS).steps == 128
    with pytest.raises(LimitExceededError):
        run(*[one] * 129)
    with pytest.raises(LimitExceededError):
        run({"if": True, "then": [one] * 128})
    interpreter, state = setup()
    with pytest.raises(LimitExceededError):
        interpreter.run((one,), state, steps=128)


def test_rng_is_cloned():
    interpreter, state = setup()
    rng = random.Random(3)
    before = rng.getstate()
    result = interpreter.run((), state, rng=rng)
    assert result.rng is not rng
    assert result.rng.getstate() == before == rng.getstate()


def test_errors_name_the_json_path():
    interpreter, state = setup()
    with pytest.raises(EffectError) as caught:
        interpreter.run((do("set_turn", player="'zz'"),), state, path="rules.setup.effects")
    assert caught.value.path == "rules.setup.effects[0].player"


def test_evaluate_reads_the_state_and_the_given_names():
    interpreter, state = setup()
    assert interpreter.evaluate("deck_count", state) == 1
    assert interpreter.evaluate("player.username", state, names={"player_id": "p2"}) == "Bo"


def test_a_config_without_rules_uses_the_default_ruleset():
    interpreter, state = setup(rules=None)
    assert interpreter.rules is DEFAULT_RULESET
    effects = interpreter.rules["actions"]["play"]["effects"]
    result = interpreter.run(effects, state, names={"player_id": "p1", "cards": (CARDS[0],)})
    assert result.state.table.top_card == CARDS[0]


@pytest.mark.parametrize("player", ["last(players)", "hand"])
def test_an_unknown_player_error_never_shows_the_value(player):
    with pytest.raises(EffectError) as caught:
        run(do("add_player_tag", player=player, tag="t"))
    message = str(caught.value)
    assert "unknown player" in message and "[0].player" in message
    assert not any(secret in message for secret in ("Bo", "p2", "Card", "c1"))

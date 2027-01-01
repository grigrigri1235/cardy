import pytest

from cardy.engine.model import Card, Hand, Player
from cardy.interpreter import (
    MAX_VALUE_DEPTH,
    MAX_VALUE_ITEMS,
    EvalContext,
    LimitExceededError,
    evaluate,
    limited_value,
    parse,
)


def run(source, **names):
    return evaluate(parse(source), EvalContext(names))


def nested(depth, leaf=1):
    for _ in range(depth):
        leaf = [leaf]
    return leaf


def test_limits():
    assert (MAX_VALUE_ITEMS, MAX_VALUE_DEPTH) == (10_000, 32)


@pytest.mark.parametrize(
    "source",
    ["[" + ",".join(["x"] * 200) + "]", "[" * 30 + "x" + "]" * 30],
    ids=["wide", "deep"],
)
def test_a_result_fed_back_in_hits_the_limit(source):
    x = 1
    with pytest.raises(LimitExceededError):
        for _ in range(20):
            x = run(source, x=x)


def test_a_huge_list_argument_hits_the_limit():
    cards = [Card(f"card-{i}", {"r": "a"}) for i in range(200)]
    with pytest.raises(LimitExceededError):
        run("any_card(c, 'r', x)", c=cards, x=list(range(100_000)))


@pytest.mark.parametrize(
    "value",
    [
        [0] * MAX_VALUE_ITEMS,
        [[0] * (MAX_VALUE_ITEMS - 1)],
        [[0] * 4999] * 2,
        {"a": [0] * (MAX_VALUE_ITEMS - 1)},
        nested(MAX_VALUE_DEPTH),
        {"a": nested(MAX_VALUE_DEPTH - 1)},
    ],
    ids=["flat", "nested", "shared", "mapping", "depth", "mapping-depth"],
)
def test_a_value_at_a_limit_passes(value):
    limited_value(value)
    run("x", x=value)


@pytest.mark.parametrize(
    "value",
    [
        [0] * (MAX_VALUE_ITEMS + 1),
        [[0] * MAX_VALUE_ITEMS],
        [[0] * 5000] * 2,
        {"a": [0] * MAX_VALUE_ITEMS},
        [{"a": [0] * (MAX_VALUE_ITEMS - 1)}],
        nested(MAX_VALUE_DEPTH + 1),
        {"a": nested(MAX_VALUE_DEPTH)},
        nested(100_000),
    ],
    ids=[
        "flat",
        "nested",
        "shared",
        "mapping",
        "mapping-in-list",
        "depth",
        "mapping-depth",
        "very-deep",
    ],
)
def test_a_value_over_a_limit_raises(value):
    with pytest.raises(LimitExceededError):
        limited_value(value)
    with pytest.raises(LimitExceededError):
        run("x", x=value)


def test_a_value_that_contains_itself_raises():
    items = []
    items.extend([items, items])
    mapping = {}
    mapping["self"] = mapping
    for value in (items, mapping):
        with pytest.raises(LimitExceededError):
            limited_value(value)


def test_lists_become_tuples_and_mappings_stay():
    mapping = {"a": [1]}
    result = limited_value([[1], mapping])
    assert result == ((1,), mapping)
    assert result[1] is mapping


def test_the_error_carries_path_and_column():
    with pytest.raises(LimitExceededError) as caught:
        limited_value(nested(MAX_VALUE_DEPTH + 1), path="rules.a", column=3)
    assert (caught.value.path, caught.value.column) == ("rules.a", 3)
    with pytest.raises(LimitExceededError) as caught:
        evaluate(
            parse("1 == x"),
            EvalContext({"x": [0] * (MAX_VALUE_ITEMS + 1)}),
            path="rules.b",
        )
    assert (caught.value.path, caught.value.column) == ("rules.b", 6)


def test_a_list_literal_is_limited():
    assert len(run("[x]", x=[0] * (MAX_VALUE_ITEMS - 1))) == 1
    with pytest.raises(LimitExceededError):
        run("[x, 1]", x=[0] * (MAX_VALUE_ITEMS - 1))
    with pytest.raises(LimitExceededError):
        run("[x]", x=nested(MAX_VALUE_DEPTH))


def test_members_and_query_results_are_limited():
    long = [0] * MAX_VALUE_ITEMS
    # The mapping's own entry is the one item too many.
    with pytest.raises(LimitExceededError):
        run("m.a", m={"a": long})
    players = [Player(f"p{i}", "n", Hand(())) for i in range(MAX_VALUE_ITEMS + 1)]
    with pytest.raises(LimitExceededError):
        evaluate(parse("players_without_tag('out')"), EvalContext({}, players=players))


def test_a_full_deck_hands_and_melds_are_inside_the_limits():
    deck = [Card(f"card-{i}", {"rank": str(i % 13)}) for i in range(108)]
    hands = {f"p{i}": deck[i * 8 : i * 8 + 8] for i in range(4)}
    melds = [deck[i : i + 3] for i in range(0, 108, 3)]
    assert run("deck", deck=deck) == tuple(deck)
    assert run("hands.p1", hands=hands) == tuple(deck[8:16])
    assert run("melds", melds=melds) == tuple(tuple(meld) for meld in melds)
    assert len(run("[deck, melds]", deck=deck, melds=melds)) == 2


@pytest.mark.parametrize(
    ("wanted", "any_result", "all_result"),
    [
        ("'7'", True, False),
        ("['7', '8']", True, True),
        ("[null, 7, true, [1], m, '8']", True, False),
        ("[7, 8]", False, False),
        ("null", False, False),
    ],
)
def test_card_matching_keeps_its_meaning(wanted, any_result, all_result):
    cards = [Card("card-1", {"rank": "7"}), Card("card-2", {"rank": "8"})]
    names = {"c": cards, "m": {}}
    assert run(f"any_card(c, 'rank', {wanted})", **names) is any_result
    assert run(f"all_cards(c, 'rank', {wanted})", **names) is all_result


def test_a_missing_attribute_matches_null():
    assert run("all_cards(c, 'rank', [null])", c=[Card("card-1")]) is True

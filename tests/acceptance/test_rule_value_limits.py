"""Acceptance tests for #132: rule values that are too big or too deep.

Such a value gives LimitExceededError, never a hang, MemoryError or
RecursionError. This holds for values read from names and for results.
"""

import importlib
from types import SimpleNamespace

import pytest

from cardy.engine.model import Card


@pytest.fixture
def lang():
    parser = importlib.import_module("cardy.interpreter.parser")
    evaluator = importlib.import_module("cardy.interpreter.evaluator")
    errors = importlib.import_module("cardy.interpreter.errors")
    nodes = importlib.import_module("cardy.interpreter.ast_nodes")

    def run(source, names=None):
        ctx = evaluator.EvalContext(names=names or {})
        return evaluator.evaluate(parser.parse(source), ctx)

    return SimpleNamespace(
        run=run,
        evaluator=evaluator,
        n=nodes,
        LimitError=errors.LimitExceededError,
    )


def nested(levels):
    value = []
    for _ in range(levels):
        value = [value]
    return value


def deck():
    """108 cards with distinct ids."""
    ranks = [str(number) for number in range(2, 11)] + ["J", "Q", "K", "A"]
    suits = ("hearts", "spades", "clubs", "diamonds")
    faces = [(rank, suit) for suit in suits for rank in ranks] * 2
    faces += [("joker", "none")] * 4
    return [
        Card(f"c-{i}", {"rank": rank, "suit": suit})
        for i, (rank, suit) in enumerate(faces)
    ]


# --- too big or too deep ---------------------------------------------------


def test_a_result_fed_back_200_times_wide_exceeds_the_limit_by_the_3rd_use(lang):
    source = "[" + ",".join(["x"] * 200) + "]"
    value = 1
    with pytest.raises(lang.LimitError):
        # Never raise this bound: without a limit a 4th use fills the memory.
        for _ in range(3):
            value = lang.run(source, {"x": value})


def test_a_result_fed_back_30_levels_deeper_exceeds_the_limit_within_40_uses(lang):
    source = "[" * 30 + "x" + "]" * 30
    value = 1
    with pytest.raises(lang.LimitError):
        for _ in range(40):
            value = lang.run(source, {"x": value})


def test_any_card_against_a_list_of_100000_values_exceeds_the_limit(lang):
    names = {
        "c": [Card(f"c-{i}", {"r": "none"}) for i in range(200)],
        "x": list(range(100_000)),
    }
    with pytest.raises(lang.LimitError):
        lang.run("any_card(c, 'r', x)", names)


@pytest.mark.parametrize(
    ("source", "names"),
    [
        ("v", {"v": nested(5000)}),
        ("m.v", {"m": {"v": nested(5000)}}),
    ],
    ids=["name", "mapping member"],
)
def test_reading_a_very_deep_list_exceeds_the_limit(lang, source, names):
    with pytest.raises(lang.LimitError):
        lang.run(source, names)


# --- normal values still work ----------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("count(deck)", lambda cards: 108),
        ("first(deck)", lambda cards: cards[0]),
        ("last(deck)", lambda cards: cards[-1]),
        ("any_card(deck, 'rank', 'joker')", lambda cards: True),
        ("any_card(deck, 'rank', ['1', 'Z'])", lambda cards: False),
        ("all_cards(deck, 'suit', 'hearts')", lambda cards: False),
        (
            "all_cards(deck, 'suit', ['hearts','spades','clubs','diamonds','none'])",
            lambda cards: True,
        ),
        ("deck", lambda cards: tuple(cards)),
        ("[deck, 1, 'a', null]", lambda cards: (tuple(cards), 1, "a", None)),
    ],
)
def test_a_full_deck_is_within_the_limits(lang, source, expected):
    cards = deck()
    assert lang.run(source, {"deck": cards}) == expected(cards)


def test_a_list_of_hands_is_within_the_limits(lang):
    cards = deck()
    hands = [cards[start : start + 27] for start in range(0, 108, 27)]
    expected = tuple(tuple(hand) for hand in hands)
    names = {"hands": hands}
    assert lang.run("hands", names) == expected
    assert lang.run("count(hands)", names) == 4
    assert lang.run("last(hands)", names) == expected[-1]


# --- node limit ------------------------------------------------------------


def test_more_than_512_node_visits_still_exceed_the_limit(lang):
    # Built from nodes: as text this would hit the source length limit first.
    n = lang.n
    node = n.ListLiteral(tuple(n.Literal(1) for _ in range(512)))
    context = lang.evaluator.EvalContext(names={})
    with pytest.raises(lang.LimitError):
        lang.evaluator.evaluate(node, context)

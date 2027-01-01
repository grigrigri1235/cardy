from dataclasses import dataclass

import pytest

from cardy.engine.model import Card, Hand, Player
from cardy.interpreter import EvalContext, ExpressionEvalError, evaluate, parse
from cardy.interpreter.queries import QUERY_FUNCTIONS


@dataclass(frozen=True, slots=True)
class TaggedPlayer(Player):
    tags: tuple[str, ...] = ()


def seat(player_id, *tags, cards=0):
    hand = Hand(tuple(Card(f"{player_id}-{i}") for i in range(cards)))
    return TaggedPlayer(player_id, player_id.upper(), hand, tags)


SEATS = (seat("a", cards=2), seat("b", "out"), seat("c"), seat("d", "out"))
HAND = (Card("c1", {"color": "red", "n": "1"}), Card("c2", {"color": "red"}))


def run(source, players=SEATS, direction=1, removed=None):
    context = EvalContext(
        {"hand": HAND, "nobody": None},
        players=players,
        turn_direction=direction,
        orderings={"ranks": ("3", "4", "5")},
        removed_seat=removed,
    )
    return evaluate(parse(source), context)


def test_exactly_the_18_names():
    assert set(QUERY_FUNCTIONS) == set(
        "order_index in_ordering count first last without players_with_tag "
        "players_without_tag has_tag player_exists next_player_id hand_size "
        "player_name all_equal any_card all_cards min_val max_val".split()
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("order_index('ranks', '4')", 1),
        ("order_index('ranks', '9')", None),
        ("order_index('ranks', null)", None),
        ("in_ordering('ranks', '3')", True),
        ("in_ordering('ranks', '9')", False),
        ("count([1, 2])", 2),
        ("count(null)", 0),
        ("first([1, 2])", 1),
        ("last([1, 2])", 2),
        ("first([])", None),
        ("last(null)", None),
        ("without([1, true, 2, 1], 1)", (True, 2)),
        ("without(null, 1)", ()),
        ("players_with_tag('out')", ("b", "d")),
        ("players_without_tag('out')", ("a", "c")),
        ("has_tag('b', 'out')", True),
        ("has_tag('a', 'out')", False),
        ("has_tag('z', 'out')", False),
        ("has_tag(nobody, 'out')", False),
        ("player_exists('a')", True),
        ("player_exists('z')", False),
        ("player_exists(null)", False),
        ("hand_size('a')", 2),
        ("hand_size('z')", None),
        ("hand_size(null)", None),
        ("player_name('a')", "A"),
        ("player_name('z')", None),
        ("player_name(null)", None),
        ("all_equal([])", True),
        ("all_equal([1])", True),
        ("all_equal([1, 1])", True),
        ("all_equal([1, true])", False),
        ("all_equal(hand, 'color')", True),
        ("all_equal(hand, 'n')", False),
        ("all_equal(null, 'n')", True),
        ("any_card(hand, 'n', '1')", True),
        ("any_card(hand, 'n', ['2', '1'])", True),
        ("any_card(hand, 'color', 'blue')", False),
        ("any_card([], 'color', 'red')", False),
        ("all_cards(hand, 'color', 'red')", True),
        ("all_cards(hand, 'color', ['blue'])", False),
        ("all_cards(null, 'color', 'red')", True),
        ("min_val([3, -1, 2])", -1),
        ("max_val([3, -1, 2])", 3),
        ("min_val([])", None),
        ("max_val(null)", None),
    ],
)
def test_results(source, expected):
    result = run(source)
    assert result == expected and type(result) is type(expected)


@pytest.mark.parametrize(
    "source",
    [
        "order_index('nope', '3')",
        "in_ordering(1, '3')",
        "count('ab')",
        "first(1)",
        "players_with_tag(null)",
        "has_tag(1, 'out')",
        "has_tag('a', 1)",
        "player_exists(1)",
        "next_player_id(1)",
        "next_player_id('a', 1)",
        "hand_size(true)",
        "all_equal(hand, 1)",
        "all_equal([1], 'n')",
        "any_card([1], 'n', 1)",
        "all_cards(hand, null, 1)",
        "min_val([1, true])",
        "max_val(['1'])",
    ],
)
def test_wrong_types(source):
    with pytest.raises(ExpressionEvalError):
        run(source)


@pytest.mark.parametrize(
    ("source", "direction", "expected"),
    [
        ("next_player_id('a')", 1, "b"),
        ("next_player_id('a')", -1, "d"),
        ("next_player_id('a', 'out')", 1, "c"),
        ("next_player_id('c', 'out')", -1, "a"),
        ("next_player_id('z')", 1, None),
        ("next_player_id(null)", 1, None),
    ],
)
def test_next_player(source, direction, expected):
    assert run(source, direction=direction) == expected


def test_next_player_tries_the_start_seat_last():
    players = (seat("a"), seat("b", "out"))
    assert run("next_player_id('a', 'out')", players) == "a"


@pytest.mark.parametrize(("direction", "expected"), [(1, "b"), (-1, "d")])
def test_next_player_when_every_seat_has_the_tag(direction, expected):
    players = tuple(seat(p, "out") for p in "abcd")
    assert run("next_player_id('a', 'out')", players, direction) == expected


@pytest.mark.parametrize(
    ("gap", "direction", "expected"),
    [(1, 1, "b"), (1, -1, "a"), (0, -1, "c"), (3, 1, "a")],
)
def test_next_player_from_the_gap_of_a_removed_player(gap, direction, expected):
    players = (seat("a"), seat("b"), seat("c"))
    assert run("next_player_id('x')", players, direction, ("x", gap)) == expected

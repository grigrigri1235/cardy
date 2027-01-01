"""Acceptance tests for #132: evaluating expressions and the 18 query functions."""

import ast
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from cardy.engine.model import Card, Hand, Player

RANKS = ("3", "4", "5", "A", "2")
QUERY_NAMES = {
    "order_index", "in_ordering", "count", "first", "last", "without",
    "players_with_tag", "players_without_tag", "has_tag", "player_exists",
    "next_player_id", "hand_size", "player_name", "all_equal", "any_card",
    "all_cards", "min_val", "max_val",
}  # fmt: skip


@pytest.fixture
def lang():
    parser = importlib.import_module("cardy.interpreter.parser")
    evaluator = importlib.import_module("cardy.interpreter.evaluator")
    errors = importlib.import_module("cardy.interpreter.errors")
    nodes = importlib.import_module("cardy.interpreter.ast_nodes")

    def run(source, names=None, *, path="", **context):
        ctx = evaluator.EvalContext(names=names or {}, **context)
        return evaluator.evaluate(parser.parse(source), ctx, path=path)

    return SimpleNamespace(
        run=run,
        parser=parser,
        evaluator=evaluator,
        n=nodes,
        InterpreterError=errors.InterpreterError,
        EvalError=errors.ExpressionEvalError,
        SyntaxError=errors.ExpressionSyntaxError,
        LimitError=errors.LimitExceededError,
    )


def card(card_id, rank, suit="hearts"):
    return Card(card_id, {"rank": rank, "suit": suit})


C3 = card("c-a", "3")
C3S = card("c-b", "3", "spades")
C4 = card("c-c", "4", "spades")


def seats(ids=("p1", "p2", "p3", "p4"), tagged=(), tag="passed"):
    players = []
    for pid in ids:
        extra = {"tags": (tag,)} if pid in tagged else {}
        hand = Hand((C3, C4)) if pid == "p1" else Hand()
        players.append(Player(pid, f"name-{pid}", hand, **extra))
    return tuple(players)


def same(actual, expected):
    """Equal and of the same type, so that True is not accepted for 1."""
    assert type(actual) is type(expected) and actual == expected, (
        f"expected {expected!r}, got {actual!r}"
    )


def check(lang, source, expected, names=None, **context):
    same(lang.run(source, names, **context), expected)


# --- operators -------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("false and (1 < 'a')", False),
        ("true or (1 < 'a')", True),
        ("1 ?? (1 < 'a')", 1),
        ("false and 1", False),
        ("true or null", True),
        ("true and false and nope", False),
        ("true and true", True),
        ("false or false", False),
        ("false or true", True),
        ("not true", False),
        ("not false", True),
        ("true or false and false", True),
        ("(true or false) and false", False),
        ("not 1 == 2", True),
        ("null ?? 0 == 0", True),
        ("null ?? null ?? 3", 3),
        ("0 ?? 5", 0),
        ("false ?? true", False),
        ("null ?? null", None),
        ("true == 1", False),
        ("false == 0", False),
        ("'1' == 1", False),
        ("null == false", False),
        ("null == null", True),
        ("true != 1", True),
        ("2 != 2", False),
        ("'a' == 'a'", True),
        ("[1, [2]] == [1, [2]]", True),
        ("[1] == [true]", False),
        ("[1] == [1, 1]", False),
        ("1 < 2", True),
        ("2 <= 2", True),
        ("-1 > 0", False),
        ("2 >= 3", False),
        ("2 in [1, 2]", True),
        ("3 in [1, 2]", False),
        ("3 not in [1, 2]", True),
        ("true in [1]", False),
        ("1 in [true]", False),
        ("1 in []", False),
        ("1 in null", False),
        ("1 not in null", True),
        ("null.x.y", None),
        ("[1, 'a']", (1, "a")),
        ("[]", ()),
        ("'__import__(\"os\")'", '__import__("os")'),
    ],
)
def test_operator_result(lang, source, expected):
    check(lang, source, expected)


@pytest.mark.parametrize(
    "source",
    [
        "1 and true", "true and 1", "null and true", "'a' or true",
        "false or null", "not 1", "not null", "not []",
        "1 < 'a'", "'a' < 'b'", "true < 2", "1 <= false", "null > 1",
        "1 >= null", "[1] < [2]", "'a' in 'abc'", "1 in 1", "1 not in true",
    ],
)  # fmt: skip
def test_operator_rejects_wrong_types(lang, source):
    with pytest.raises(lang.EvalError):
        lang.run(source)


def test_plain_names_come_from_the_context_and_lists_become_tuples(lang):
    names = {"vars": {"n": 2}, "table": [C3, C4], "top_card": C4}
    check(lang, "vars.n", 2, names)
    check(lang, "table", (C3, C4), names)
    check(lang, "top_card in table", True, names)
    check(lang, "top_card == top_card", True, names)


def test_attribute_access_on_card_player_and_mapping(lang):
    player = seats(tagged=("p1",))[0]
    names = {"card": C4, "player": player, "params": {"color": "red"}}
    check(lang, "card.card_id", "c-c", names)
    check(lang, "card.rank", "4", names)
    check(lang, "card.color", None, names)
    check(lang, "player.player_id", "p1", names)
    check(lang, "player.username", "name-p1", names)
    check(lang, "player.tags", ("passed",), names)
    check(lang, "player.hand_size", 2, names)
    check(lang, "params.color", "red", names)
    check(lang, "params.missing", None, names)


@pytest.mark.parametrize("name", ["nope", "True", "None", "self", "count", "eval"])
def test_unknown_name_is_an_eval_error(lang, name):
    with pytest.raises(lang.EvalError):
        lang.run(name, {"a": 1})


def test_eval_error_carries_path_and_column(lang):
    path = "rules.actions.play.guard"
    with pytest.raises(lang.EvalError) as info:
        lang.run("true and nope", path=path)
    assert info.value.path == path
    assert info.value.column == 10, "column of the unknown name"
    assert path in str(info.value) and "column 10" in str(info.value)


# --- safety ----------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "eval('1')", "exec('x = 1')", "open('/etc/passwd')", "print(1)",
        "getattr(card, 'rank')", "globals()", "len([1])", "str(1)",
        "range(1000000000)", "Count([1])", "nope()",
    ],
)  # fmt: skip
def test_call_to_unknown_function_is_an_eval_error(lang, source):
    with pytest.raises(lang.EvalError):
        lang.run(source, {"card": C3})


def test_a_python_callable_in_the_names_is_never_called(lang):
    calls = []
    names = {"hook": lambda: calls.append(1), "m": {"run": lambda: calls.append(2)}}
    with pytest.raises(lang.EvalError):
        lang.run("hook()", names)
    with pytest.raises(lang.SyntaxError):
        lang.run("m.run()", names)
    assert calls == []


@pytest.mark.parametrize(
    "member", ["attributes", "to_dict", "get", "items", "keys", "mro", "_secret"]
)
def test_card_and_mapping_members_are_not_reachable(lang, member):
    names = {"card": C3, "m": {"a": 1}}
    check(lang, f"card.{member}", None, names)
    check(lang, f"m.{member}", None, names)


@pytest.mark.parametrize(
    "member", ["hand", "to_dict", "count", "index", "_secret", "nope"]
)
def test_player_members_outside_the_whitelist_are_errors(lang, member):
    with pytest.raises(lang.EvalError):
        lang.run(f"player.{member}", {"player": seats()[0]})


@pytest.mark.parametrize(
    "value",
    ["abc", 1, True, (1, 2), SimpleNamespace(x="secret"), Hand((C3,))],
    ids=["str", "int", "bool", "tuple", "object", "Hand"],
)
def test_attribute_on_anything_else_is_an_eval_error(lang, value):
    for member in ("x", "upper", "real", "cards", "count"):
        with pytest.raises(lang.EvalError):
            lang.run(f"v.{member}", {"v": value})


def test_dunder_text_never_reaches_an_object(lang):
    for source in ("card.__class__", "card.rank.__class__", "__builtins__"):
        with pytest.raises(lang.SyntaxError):
            lang.run(source, {"card": C3})


def test_large_numbers_and_strings_stay_plain_values(lang):
    check(lang, "9" * 1024, int("9" * 1024))
    check(lang, "9" * 500 + " > 1", True)
    check(lang, "'" + "x" * 1022 + "'", "x" * 1022)
    for source in ("9" * 1025, "'" + "x" * 2_000_000 + "'"):
        with pytest.raises(lang.LimitError):
            lang.run(source)


def test_interpreter_source_never_calls_eval_exec_or_getattr():
    package = Path(__file__).parents[2] / "src" / "cardy" / "interpreter"
    for name in ("evaluator.py", "queries.py"):
        assert (package / name).is_file(), f"src/cardy/interpreter/{name} should exist"
    for file in package.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            used = getattr(node, "id", getattr(node, "attr", None))
            if isinstance(node, ast.Attribute) and used == "eval":
                continue
            assert used not in {"eval", "exec", "getattr"}, f"{file.name} uses {used}"


# --- evaluation limit ------------------------------------------------------


def test_512_node_visits_pass_and_513_exceed_the_limit(lang):
    assert lang.evaluator.MAX_EVAL_NODES == 512
    context = lang.evaluator.EvalContext(names={})

    def wide(items):
        node = lang.n.ListLiteral(tuple(lang.n.Literal(1) for _ in range(items)))
        return lang.evaluator.evaluate(node, context)

    assert len(wide(511)) == 511
    assert len(wide(511)) == 511, "the count starts again on every evaluate call"
    with pytest.raises(lang.LimitError):
        wide(512)


def test_skipped_operands_do_not_count_as_visits(lang):
    n = lang.n
    big = n.ListLiteral(tuple(n.Literal(1) for _ in range(600)))
    context = lang.evaluator.EvalContext(names={})
    for node, expected in (
        (n.BoolOp("or", (n.Literal(True), big)), True),
        (n.BoolOp("and", (n.Literal(False), big)), False),
        (n.Coalesce(n.Literal(1), big), 1),
    ):
        same(lang.evaluator.evaluate(node, context), expected)


# --- query functions -------------------------------------------------------


def test_query_registry_has_exactly_the_18_names(lang):
    queries = importlib.import_module("cardy.interpreter.queries")
    assert set(queries.QUERY_FUNCTIONS) == QUERY_NAMES


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("order_index('3', 'ranks')", 0),
        ("order_index('2', 'ranks')", 4),
        ("order_index('K', 'ranks')", None),
        ("order_index(null, 'ranks')", None),
        ("in_ordering('A', 'ranks')", True),
        ("in_ordering('K', 'ranks')", False),
        ("in_ordering(null, 'ranks')", False),
        ("count([1, 1, 2])", 3),
        ("count([])", 0),
        ("count(null)", 0),
        ("first([7, 8])", 7),
        ("first([])", None),
        ("first(null)", None),
        ("last([7, 8])", 8),
        ("last([])", None),
        ("last(null)", None),
        ("without([1, 2, 1], 1)", (2,)),
        ("without([1, 2], 3)", (1, 2)),
        ("without([true, 1, '1'], 1)", (True, "1")),
        ("without([], 1)", ()),
        ("without(null, 1)", ()),
        ("all_equal([2, 2])", True),
        ("all_equal([2, 3])", False),
        ("all_equal([1, true])", False),
        ("all_equal([5])", True),
        ("all_equal([])", True),
        ("all_equal(null)", True),
        ("all_equal(pair, 'rank')", True),
        ("all_equal(hand, 'rank')", False),
        ("all_equal(pair)", False),
        ("any_card(hand, 'rank', '4')", True),
        ("any_card(hand, 'rank', 'A')", False),
        ("any_card(hand, 'rank', ['A', '4'])", True),
        ("any_card(hand, 'rank', [])", False),
        ("any_card(hand, 'colour', 'red')", False),
        ("any_card([], 'rank', '3')", False),
        ("any_card(null, 'rank', '3')", False),
        ("all_cards(pair, 'rank', '3')", True),
        ("all_cards(hand, 'rank', '3')", False),
        ("all_cards(hand, 'rank', ['3', '4'])", True),
        ("all_cards([], 'rank', '3')", True),
        ("all_cards(null, 'rank', '3')", True),
        ("min_val([3, -1, 2])", -1),
        ("min_val([])", None),
        ("min_val(null)", None),
        ("max_val([3, -1, 2])", 3),
        ("max_val([])", None),
        ("max_val(null)", None),
    ],
)
def test_value_query(lang, source, expected):
    names = {"pair": [C3, C3S], "hand": [C3, C3S, C4]}
    check(lang, source, expected, names, orderings={"ranks": RANKS})


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("players_with_tag('passed')", ("p2", "p4")),
        ("players_with_tag('nobody')", ()),
        ("players_without_tag('passed')", ("p1", "p3")),
        ("players_without_tag('nobody')", ("p1", "p2", "p3", "p4")),
        ("has_tag('p2', 'passed')", True),
        ("has_tag('p1', 'passed')", False),
        ("has_tag('zz', 'passed')", False),
        ("has_tag(null, 'passed')", False),
        ("player_exists('p3')", True),
        ("player_exists('zz')", False),
        ("player_exists(null)", False),
        ("hand_size('p1')", 2),
        ("hand_size('p2')", 0),
        ("hand_size('zz')", None),
        ("hand_size(null)", None),
        ("player_name('p3')", "name-p3"),
        ("player_name('zz')", None),
        ("player_name(null)", None),
    ],
)
def test_player_query(lang, source, expected):
    check(lang, source, expected, players=seats(tagged=("p2", "p4")))


@pytest.mark.parametrize(
    ("source", "direction", "tagged", "expected"),
    [
        ("next_player_id('p1')", 1, (), "p2"),
        ("next_player_id('p4')", 1, (), "p1"),
        ("next_player_id('p1')", -1, (), "p4"),
        ("next_player_id('p3')", -1, (), "p2"),
        ("next_player_id('p1')", 1, ("p2",), "p2"),
        ("next_player_id('p1', 'passed')", 1, ("p2",), "p3"),
        ("next_player_id('p1', 'passed')", -1, ("p4", "p3"), "p2"),
        ("next_player_id('p2', 'passed')", 1, ("p1", "p3", "p4"), "p2"),
        ("next_player_id('p2', 'passed')", 1, ("p1", "p2", "p3", "p4"), "p3"),
        ("next_player_id('p2', 'passed')", -1, ("p1", "p2", "p3", "p4"), "p1"),
        ("next_player_id('zz')", 1, (), None),
        ("next_player_id(null)", 1, (), None),
    ],
)
def test_next_player_id(lang, source, direction, tagged, expected):
    check(
        lang, source, expected,
        players=seats(tagged=tagged), turn_direction=direction,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("removed", "direction", "tagged", "expected"),
    [
        (("p2", 1), 1, (), "p3"),
        (("p2", 1), -1, (), "p1"),
        (("p2", 1), 1, ("p3",), "p4"),
        (("p2", 1), -1, ("p1",), "p4"),
        (("p4", 3), 1, (), "p1"),
        (("p4", 3), -1, (), "p3"),
        (("p1", 0), 1, (), "p2"),
        (("p1", 0), -1, (), "p4"),
    ],
)
def test_next_player_id_walks_from_the_gap_of_a_removed_player(
    lang, removed, direction, tagged, expected
):
    ids = tuple(p for p in ("p1", "p2", "p3", "p4") if p != removed[0])
    skip = ", 'passed'" if tagged else ""
    check(
        lang, f"next_player_id('{removed[0]}'{skip})", expected,
        players=seats(ids, tagged), turn_direction=direction, removed_seat=removed,
    )  # fmt: skip


@pytest.mark.parametrize(
    "source",
    [
        "order_index('3', 1)", "in_ordering('3', null)",
        "order_index('3', 'nope')", "in_ordering('3', 'nope')",
        "count(1)", "count('abc')", "first('abc')", "last(true)",
        "without(1, 1)", "players_with_tag(1)", "players_without_tag(null)",
        "has_tag(1, 'passed')", "has_tag('p1', 1)", "player_exists(1)",
        "next_player_id(1)", "next_player_id('p1', 1)", "hand_size(1)",
        "player_name([])", "all_equal(1)", "all_equal([1], 2)",
        "any_card(1, 'rank', '3')", "all_cards('abc', 'rank', '3')",
        "min_val(1)", "min_val(['a'])", "min_val([1, true])",
        "max_val('12')", "max_val([1, null])",
    ],
)  # fmt: skip
def test_query_rejects_wrong_types(lang, source):
    with pytest.raises(lang.EvalError):
        lang.run(source, players=seats(), orderings={"ranks": RANKS})


@pytest.mark.parametrize(
    "source",
    [
        "order_index('3')", "in_ordering('3')", "count()", "first([], [])",
        "last()", "without([])", "players_with_tag()",
        "players_without_tag('a', 'b')", "has_tag('p1')", "player_exists()",
        "next_player_id()", "next_player_id('p1', 'a', 'b')", "hand_size()",
        "player_name('p1', 'p2')", "all_equal()", "any_card([], 'rank')",
        "all_cards([], 'rank', '3', 1)", "min_val(1, 2)", "max_val()",
    ],
)  # fmt: skip
def test_query_rejects_wrong_number_of_arguments(lang, source):
    with pytest.raises(lang.EvalError):
        lang.run(source, players=seats(), orderings={"ranks": RANKS})


def test_package_reexports_evaluate_and_eval_context(lang):
    package = importlib.import_module("cardy.interpreter")
    assert package.evaluate is lang.evaluator.evaluate
    assert package.EvalContext is lang.evaluator.EvalContext

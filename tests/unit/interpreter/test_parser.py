from dataclasses import FrozenInstanceError, fields

import pytest

from cardy.interpreter import parse
from cardy.interpreter.ast_nodes import (
    Attribute,
    BoolOp,
    Call,
    Coalesce,
    Compare,
    ListLiteral,
    Literal,
    Name,
    Not,
)
from cardy.interpreter.errors import ExpressionSyntaxError, LimitExceededError
from cardy.interpreter.parser import MAX_AST_DEPTH

a, b, c = Name("a"), Name("b"), Name("c")


@pytest.mark.parametrize(
    ("source", "node"),
    [
        ("1", Literal(1)),
        ("-1", Literal(-1)),
        ("'x'", Literal("x")),
        ("true", Literal(True)),
        ("false", Literal(False)),
        ("null", Literal(None)),
        ("a", a),
        ("[]", ListLiteral(())),
        ("[a, b]", ListLiteral((a, b))),
        ("f()", Call("f", ())),
        ("f(a, b)", Call("f", (a, b))),
        ("(a)", a),
        ("a.b.c", Attribute(Attribute(a, "b"), "c")),
        ("f().b", Attribute(Call("f", ()), "b")),
        ("not not a", Not(Not(a))),
        ("a or b or c", BoolOp("or", (a, b, c))),
        ("a and b and c", BoolOp("and", (a, b, c))),
        ("(a or b) or c", BoolOp("or", (BoolOp("or", (a, b)), c))),
        ("a or b and c", BoolOp("or", (a, BoolOp("and", (b, c))))),
        ("not a and b", BoolOp("and", (Not(a), b))),
        ("not a == b", Not(Compare("==", a, b))),
        ("a ?? 0 == 1", Compare("==", Coalesce(a, Literal(0)), Literal(1))),
        ("a ?? b ?? c", Coalesce(Coalesce(a, b), c)),
        ("a ?? b.c", Coalesce(a, Attribute(b, "c"))),
        ("a not in b", Compare("not in", a, b)),
        *[(f"a {op} b", Compare(op, a, b)) for op in ("==", "!=", "<", "<=", ">", ">=", "in")],
    ],
)
def test_parses(source, node):
    assert parse(source) == node


def test_columns():
    node = parse("not a.b == f(1)")
    assert node.column == 1
    compare = node.operand
    assert (compare.column, compare.left.column, compare.right.column) == (9, 6, 12)
    assert fields(node)[-1].name == "column"


def test_nodes_are_frozen():
    with pytest.raises(FrozenInstanceError):
        parse("a").name = "b"


@pytest.mark.parametrize(
    ("source", "column"),
    [
        ("", 1),
        ("  ", 1),
        ("a[0]", 2),
        ("a.b()", 4),
        ("1 < 2 < 3", 7),
        ("(1", 3),
        ("1)", 2),
        ("1 -1", 3),
        ("1.5", 3),
        ("[1,]", 4),
        ("f(a,)", 5),
        ("a.in", 3),
        ("a.", 3),
        ("a not b", 7),
        ("a == not b", 6),
        ("or", 1),
        ("True x", 6),
    ],
)
def test_syntax_errors(source, column):
    with pytest.raises(ExpressionSyntaxError) as caught:
        parse(source, path="rules.x")
    assert (caught.value.column, caught.value.path) == (column, "rules.x")


def _parens(n):
    return "(" * n + "a" + ")" * n


@pytest.mark.parametrize(
    ("deepest", "too_deep"),
    [
        (_parens(31), _parens(32)),
        ("not " * 31 + "a", "not " * 32 + "a"),
        ("[" * 32 + "]" * 32, "[" * 33 + "]" * 33),
        ("f(" * 31 + "a" + ")" * 31, "f(" * 32 + "a" + ")" * 32),
        ("a" + ".b" * 31, "a" + ".b" * 32),
        ("a" + "??a" * 31, "a" + "??a" * 32),
    ],
)
def test_depth_limit(deepest, too_deep):
    assert MAX_AST_DEPTH == 32
    parse(deepest)
    with pytest.raises(LimitExceededError):
        parse(too_deep)


@pytest.mark.parametrize("opener", ["(", "[", "not ", "f("])
def test_deep_nesting_is_a_limit_error_not_a_recursion_error(opener):
    with pytest.raises(LimitExceededError):
        parse((opener * 500)[:1024])


def test_length_limit_carries_path():
    with pytest.raises(LimitExceededError) as caught:
        parse("a" * 1025, path="p")
    assert caught.value.path == "p"

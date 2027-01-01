"""Acceptance tests for #131: reading a rule expression, limits and errors."""

import dataclasses
import importlib
from types import SimpleNamespace

import pytest

from cardy.contracts.errors import EngineError

ERRORS = (
    "InterpreterError",
    "ExpressionSyntaxError",
    "ExpressionEvalError",
    "LimitExceededError",
    "EffectError",
)


@pytest.fixture
def lang():
    parser = importlib.import_module("cardy.interpreter.parser")
    lexer = importlib.import_module("cardy.interpreter.lexer")
    errors = importlib.import_module("cardy.interpreter.errors")
    nodes = importlib.import_module("cardy.interpreter.ast_nodes")
    return SimpleNamespace(
        parse=parser.parse,
        tokenize=lexer.tokenize,
        parser=parser,
        lexer=lexer,
        errors=errors,
        n=nodes,
        **{name: getattr(errors, name) for name in ERRORS},
    )


def lit(lang, value):
    return lang.n.Literal(value)


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("0", 0),
        ("42", 42),
        ("-1", -1),
        ("true", True),
        ("false", False),
        ("null", None),
        ("'abc'", "abc"),
        ('"abc"', "abc"),
        ("''", ""),
        (r"'a\'b'", "a'b"),
        (r'"a\"b"', 'a"b'),
        (r"'a\\b'", "a\\b"),
        ("'__class__'", "__class__"),
    ],
)
def test_literal_parses_to_literal_node_with_exact_type(lang, source, value):
    node = lang.parse(source)
    assert node == lang.n.Literal(value), f"{source!r} should be Literal({value!r})"
    assert type(node.value) is type(value)


def test_each_grammar_rule_parses_to_its_node(lang):
    n = lang.n
    a, b, c = n.Name("a"), n.Name("b"), n.Name("c")
    one, two = lit(lang, 1), lit(lang, 2)
    cases = {
        "a": a,
        "_a1": n.Name("_a1"),
        "a__b": n.Name("a__b"),
        "[]": n.ListLiteral(()),
        "[1, 2]": n.ListLiteral((one, two)),
        "[[1], a]": n.ListLiteral((n.ListLiteral((one,)), a)),
        "f()": n.Call("f", ()),
        "f(1, a)": n.Call("f", (one, a)),
        "a.b": n.Attribute(a, "b"),
        "a.b.c": n.Attribute(n.Attribute(a, "b"), "c"),
        "f(a).b": n.Attribute(n.Call("f", (a,)), "b"),
        "(a)": a,
        "not a": n.Not(a),
        "not not a": n.Not(n.Not(a)),
        "a or b or c": n.BoolOp("or", (a, b, c)),
        "a and b and c": n.BoolOp("and", (a, b, c)),
        "a ?? b": n.Coalesce(a, b),
        "a ?? b ?? c": n.Coalesce(n.Coalesce(a, b), c),
        " \t\na\n==\t1 ": n.Compare("==", a, one),
    }
    for op in ("==", "!=", "<", "<=", ">", ">=", "in", "not in"):
        cases[f"a {op} b"] = n.Compare(op, a, b)
    for source, expected in cases.items():
        assert lang.parse(source) == expected, f"{source!r} should parse to {expected}"


def test_operator_precedence_is_or_and_not_comparison_coalesce_postfix(lang):
    n = lang.n
    a, b, c, d = (n.Name(x) for x in "abcd")
    zero, one = lit(lang, 0), lit(lang, 1)
    cases = {
        "a or b and c": n.BoolOp("or", (a, n.BoolOp("and", (b, c)))),
        "a and b or c": n.BoolOp("or", (n.BoolOp("and", (a, b)), c)),
        "not a and b": n.BoolOp("and", (n.Not(a), b)),
        "not a == b": n.Not(n.Compare("==", a, b)),
        "not a in b": n.Not(n.Compare("in", a, b)),
        "a not in b and c": n.BoolOp("and", (n.Compare("not in", a, b), c)),
        "a == b or c < d": n.BoolOp(
            "or", (n.Compare("==", a, b), n.Compare("<", c, d))
        ),
        "a ?? 0 == 1": n.Compare("==", n.Coalesce(a, zero), one),
        "a == b ?? c": n.Compare("==", a, n.Coalesce(b, c)),
        "a.b ?? c.d": n.Coalesce(n.Attribute(a, "b"), n.Attribute(c, "d")),
        "(a or b) and c": n.BoolOp("and", (n.BoolOp("or", (a, b)), c)),
        "(a < b) == c": n.Compare("==", n.Compare("<", a, b), c),
    }
    for source, expected in cases.items():
        assert lang.parse(source) == expected, f"{source!r} should parse to {expected}"


@pytest.mark.parametrize(
    ("source", "column"),
    [
        ("", 1),
        ("1 + 2", 3),
        ("a[0]", 2),
        ("a?.b", 2),
        ("a.b()", 4),
        ("1 < 2 < 3", 7),
        ("(1", 3),
        ("'abc", 1),
        ("1 2", 3),
        ("[1,]", 4),
        ("f(1,)", 5),
        ("a &", 3),
    ],
)
def test_syntax_error_reports_1_based_column(lang, source, column):
    with pytest.raises(lang.ExpressionSyntaxError) as info:
        lang.parse(source)
    assert info.value.column == column, f"{source!r} should fail at column {column}"
    assert f"column {column}" in str(info.value)


@pytest.mark.parametrize(
    "source",
    [
        "   ", "a - b", "a * b", "a / b", "a % b", "a-1", "- 1", "-a", "1.5",
        "a = 1", "!a", "a && b", "a || b", "a ? b : c", "a.", ".a", "a.1",
        "a.(b)", "a..b", "()", "1)", "[1", "f(", "f(1", "(a)(1)", "a not b",
        "a < b == c", "a in b in c", '"abc', r"'a\nb'", r"'a\x41'", "'a\\",
        "and", "or 1", "not", "in", "a.in", "a.null", "a; b", "a # b", "{}",
        "{1: 2}", "x := 1", "lambda: 1", "a if b else c", "f(a=1)", "f(*a)",
        "a[:1]", "`a`", "é", "ａ", "²", "１",
    ],
)  # fmt: skip
def test_text_outside_the_grammar_is_a_syntax_error(lang, source):
    with pytest.raises(lang.ExpressionSyntaxError) as info:
        lang.parse(source)
    assert info.value.column is not None, f"{source!r} error needs a column"


@pytest.mark.parametrize(
    ("source", "column"),
    [
        ("__class__", 1),
        ("a.__dict__", 3),
        ("__x()", 1),
        ("__", 1),
        ("__import__('os').system('ls')", 1),
        ("[].__class__.__bases__", 4),
        ("f(a, __builtins__)", 6),
    ],
)
def test_dunder_identifier_is_rejected_by_the_lexer(lang, source, column):
    with pytest.raises(lang.ExpressionSyntaxError) as info:
        lang.tokenize(source)
    assert info.value.column == column, f"{source!r} should fail at column {column}"
    with pytest.raises(lang.ExpressionSyntaxError):
        lang.parse(source)


def test_tokenize_returns_frozen_tokens_with_columns(lang):
    tokens = importlib.import_module("cardy.interpreter.tokens")
    result = lang.tokenize("ab == 'c'")
    assert isinstance(result, tuple)
    assert all(isinstance(t, tokens.Token) for t in result)
    assert [t.column for t in result][:3] == [1, 4, 7]
    with pytest.raises(dataclasses.FrozenInstanceError):
        result[0].column = 9


def test_nodes_are_frozen_and_column_is_not_compared(lang):
    node = lang.parse("a == [f(b.c ?? 1), not d] or e")
    assert dataclasses.is_dataclass(node)
    with pytest.raises(dataclasses.FrozenInstanceError):
        node.op = "and"
    with pytest.raises(dataclasses.FrozenInstanceError):
        node.operands[1].name = "x"
    compare = node.operands[0]
    assert type(compare.right.items) is tuple
    assert type(node.operands) is tuple
    assert compare.column >= 1 and node.operands[1].column == 30
    assert lang.n.Name("a", column=5) == lang.n.Name("a")


def test_max_expression_length_is_1024(lang):
    assert lang.lexer.MAX_EXPR_LENGTH == 1024
    passing = "'" + "x" * 1022 + "'"
    assert lang.parse(passing).value == "x" * 1022
    for source in ("'" + "x" * 1023 + "'", "1" + " " * 1024, "9" * 100_000,
                   "'" + "x" * 5_000_000 + "'", "(" * 1_000_000):  # fmt: skip
        with pytest.raises(lang.LimitExceededError):
            lang.parse(source)
    with pytest.raises(lang.LimitExceededError):
        lang.tokenize("a" * 1025)


def test_large_number_within_the_length_limit_parses(lang):
    assert lang.parse("9" * 1024).value == int("9" * 1024)


DEPTH_SHAPES = {
    "parentheses": lambda k: "(" * k + "1" + ")" * k,
    "lists": lambda k: "[" * k + "1" + "]" * k,
    "not": lambda k: "not " * k + "a",
    "attributes": lambda k: "a" + ".b" * k,
    "coalesce": lambda k: "a" + " ?? a" * k,
    "calls": lambda k: "f(" * k + "1" + ")" * k,
}


@pytest.mark.parametrize("shape", DEPTH_SHAPES)
def test_depth_32_passes_and_33_exceeds_the_limit(lang, shape):
    assert lang.parser.MAX_AST_DEPTH == 32
    lang.parse(DEPTH_SHAPES[shape](31))
    with pytest.raises(lang.LimitExceededError):
        lang.parse(DEPTH_SHAPES[shape](32))


def test_wide_flat_expression_does_not_count_as_deep(lang):
    assert len(lang.parse(" or ".join(["a"] * 100)).operands) == 100


@pytest.mark.parametrize(
    "source",
    ["(" * 500, "(" * 500 + "1" + ")" * 500, "[" * 500 + "]" * 500, "f(" * 300 + "1" + ")" * 300],
    ids=["open", "balanced", "brackets", "calls"],
)
def test_very_deep_text_raises_limit_error_not_recursion_error(lang, source):
    with pytest.raises(lang.LimitExceededError):
        lang.parse(source)


def test_error_classes_share_the_engine_error_hierarchy(lang):
    assert issubclass(lang.InterpreterError, EngineError)
    for name in ERRORS:
        cls = getattr(lang, name)
        assert issubclass(cls, lang.InterpreterError), name
        assert cls.code == "RULE_ERROR", f"{name}.code should be RULE_ERROR"


@pytest.mark.parametrize(
    ("function", "source"),
    [
        ("parse", "a + 1"),
        ("parse", "__x"),
        ("parse", "a" * 1025),
        ("parse", "(" * 40 + "1" + ")" * 40),
        ("tokenize", "__x"),
        ("tokenize", "a" * 1025),
    ],
    ids=["syntax", "dunder", "length", "depth", "lex-dunder", "lex-length"],
)
def test_error_carries_the_json_path(lang, function, source):
    path = "rules.actions.play.guard"
    with pytest.raises(lang.InterpreterError) as info:
        getattr(lang, function)(source, path=path)
    assert info.value.path == path
    assert path in str(info.value)


def test_error_without_path_has_empty_path(lang):
    with pytest.raises(lang.ExpressionSyntaxError) as info:
        lang.parse("a +")
    assert info.value.path == ""


def test_package_reexports_parse_and_the_five_errors(lang):
    package = importlib.import_module("cardy.interpreter")
    assert package.parse is lang.parse
    for name in ERRORS:
        assert getattr(package, name) is getattr(lang, name), name

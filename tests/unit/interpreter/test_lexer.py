from dataclasses import FrozenInstanceError

import pytest

from cardy.interpreter.errors import ExpressionSyntaxError, LimitExceededError
from cardy.interpreter.lexer import MAX_EXPR_LENGTH, tokenize


def test_tokens_have_kind_value_and_column():
    found = [(t.kind, t.value, t.column) for t in tokenize("a.in_x >= -12 ?? 'q'\n\tnot")]
    assert found == [
        ("IDENT", "a", 1),
        ("OP", ".", 2),
        ("IDENT", "in_x", 3),
        ("OP", ">=", 8),
        ("INT", -12, 11),
        ("OP", "??", 15),
        ("STRING", "q", 18),
        ("KEYWORD", "not", 23),
    ]


def test_tokens_are_frozen():
    with pytest.raises(FrozenInstanceError):
        tokenize("a")[0].value = "b"


def test_string_escapes_and_dunder_inside_quotes():
    assert tokenize(r"'a\'b\"c\\d__e'")[0].value == "a'b\"c\\d__e"
    assert tokenize('"__class__"')[0].value == "__class__"


@pytest.mark.parametrize(
    ("source", "column"),
    [("__class__", 1), ("a.__dict__", 3), ("__x()", 1), ("__", 1)],
)
def test_dunder_rejected(source, column):
    with pytest.raises(ExpressionSyntaxError) as caught:
        tokenize(source, path="p")
    assert (caught.value.column, caught.value.path) == (column, "p")


@pytest.mark.parametrize(
    ("source", "column"),
    [
        ("1 + 2", 3),
        ("a?.b", 2),
        ("'abc", 1),
        ('x == "a\\', 6),
        (r"'a\n'", 3),
        ("a = 1", 3),
        ("!a", 1),
        ("- 1", 1),
        ("a\r", 2),
        ("é", 1),
        ("١", 1),
    ],
)
def test_bad_text_rejected(source, column):
    with pytest.raises(ExpressionSyntaxError) as caught:
        tokenize(source)
    assert caught.value.column == column


def test_length_limit():
    assert MAX_EXPR_LENGTH == 1024
    assert len(tokenize("a" * 1024)) == 1
    with pytest.raises(LimitExceededError):
        tokenize("a" * 1025)

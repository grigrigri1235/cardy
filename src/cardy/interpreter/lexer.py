"""Turn the text of an expression into tokens, in one pass."""

import re

from cardy.interpreter.errors import ExpressionSyntaxError, LimitExceededError
from cardy.interpreter.tokens import (
    IDENT,
    INT,
    KEYWORD,
    KEYWORDS,
    OP,
    STRING,
    Token,
)

MAX_EXPR_LENGTH = 1024

_PATTERN = re.compile(
    r"""
    (?P<space>[ \t\n]+)
    | (?P<int>-?[0-9]+)
    | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<string>'(?:[^'\\]|\\.)*' | "(?:[^"\\]|\\.)*")
    | (?P<op>== | != | <= | >= | \?\? | [<>.,()\[\]])
    """,
    re.VERBOSE | re.DOTALL,
)
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_ESCAPABLE = frozenset("\\'\"")


def tokenize(source: str, *, path: str = "") -> tuple[Token, ...]:
    """Return the tokens of ``source``."""
    if len(source) > MAX_EXPR_LENGTH:
        raise LimitExceededError(
            f"expression is longer than {MAX_EXPR_LENGTH} characters", path=path
        )

    def fail(message: str, position: int) -> ExpressionSyntaxError:
        return ExpressionSyntaxError(message, path=path, column=position + 1)

    tokens: list[Token] = []
    position = 0
    while position < len(source):
        match = _PATTERN.match(source, position)
        if match is None:
            if source[position] in "'\"":
                raise fail("string is not closed", position)
            raise fail(f"unexpected character {source[position]!r}", position)
        kind, text, column = match.lastgroup, match.group(), position + 1
        if kind == "int":
            tokens.append(Token(INT, int(text), column))
        elif kind == "word":
            if text.startswith("__"):
                raise fail(f"names starting with '__' are not allowed: {text!r}", position)
            tokens.append(Token(KEYWORD if text in KEYWORDS else IDENT, text, column))
        elif kind == "string":
            body = text[1:-1]
            for escape in _ESCAPE.finditer(body):
                if escape.group(1) not in _ESCAPABLE:
                    raise fail(
                        f"unknown escape {escape.group()!r}",
                        position + 1 + escape.start(),
                    )
            tokens.append(Token(STRING, _ESCAPE.sub(r"\1", body), column))
        elif kind == "op":
            tokens.append(Token(OP, text, column))
        position = match.end()
    return tuple(tokens)

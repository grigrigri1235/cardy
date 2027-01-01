"""Tokens of the rule expression language."""

from dataclasses import dataclass

INT = "INT"
STRING = "STRING"
IDENT = "IDENT"
KEYWORD = "KEYWORD"
OP = "OP"

KEYWORDS = frozenset({"or", "and", "not", "in", "true", "false", "null"})


@dataclass(frozen=True)
class Token:
    """One token. ``column`` is the 1-based position of its first character."""

    kind: str
    value: object
    column: int

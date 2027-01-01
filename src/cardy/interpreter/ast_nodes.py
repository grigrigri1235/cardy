"""Nodes of a parsed expression.

Each node's ``column`` points at the token that makes the node: the operator
for binary operators and ``.``, otherwise the first token. It does not take
part in equality.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def _column() -> int:
    return field(default=1, compare=False)


@dataclass(frozen=True)
class Literal:
    value: int | str | bool | None
    column: int = _column()


@dataclass(frozen=True)
class Name:
    name: str
    column: int = _column()


@dataclass(frozen=True)
class ListLiteral:
    items: tuple[Node, ...]
    column: int = _column()


@dataclass(frozen=True)
class Attribute:
    target: Node
    name: str
    column: int = _column()


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple[Node, ...]
    column: int = _column()


@dataclass(frozen=True)
class Not:
    operand: Node
    column: int = _column()


@dataclass(frozen=True)
class BoolOp:
    op: str
    operands: tuple[Node, ...]
    column: int = _column()


@dataclass(frozen=True)
class Compare:
    op: str
    left: Node
    right: Node
    column: int = _column()


@dataclass(frozen=True)
class Coalesce:
    left: Node
    right: Node
    column: int = _column()


Node = (
    Literal
    | Name
    | ListLiteral
    | Attribute
    | Call
    | Not
    | BoolOp
    | Compare
    | Coalesce
)

__all__ = [
    "Attribute",
    "BoolOp",
    "Call",
    "Coalesce",
    "Compare",
    "ListLiteral",
    "Literal",
    "Name",
    "Node",
    "Not",
]

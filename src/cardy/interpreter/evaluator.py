"""Evaluate a parsed expression without changing anything.

Rule text reaches only the names in the context, the query functions, the
public fields of a player, the attributes of a card and the keys of a mapping.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from cardy.engine.model import Card, Player
from cardy.interpreter.ast_nodes import (
    Attribute,
    BoolOp,
    Call,
    Coalesce,
    Compare,
    ListLiteral,
    Literal,
    Name,
    Node,
    Not,
)
from cardy.interpreter.errors import ExpressionEvalError, LimitExceededError
from cardy.interpreter.queries import QUERY_FUNCTIONS, card_value, values_equal

MAX_EVAL_NODES = 512
MAX_VALUE_ITEMS = 10_000
MAX_VALUE_DEPTH = 32


@dataclass(frozen=True)
class EvalContext:
    """What one expression can see."""

    names: Mapping[str, object]
    players: Sequence[Player] = ()
    turn_direction: int = 1
    orderings: Mapping[str, Sequence[str]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    removed_seat: tuple[str, int] | None = None


def evaluate(node: Node, context: EvalContext, *, path: str = "") -> object:
    """Return the value of *node*. Lists come back as tuples."""
    return _Evaluation(context, path).visit(node)


def limited_value(value: object, *, path: str = "", column: int | None = None) -> object:
    """Return *value* with its lists as tuples, if it is not too big or deep.

    Every element of a list and every value of a mapping is one item, counted
    in total over all levels. A list or mapping that appears in several places
    counts again at each one. Cards, players and other objects are one item.
    Each list or mapping is one level of depth. Mappings are checked but
    returned as they are.

    Raises ``LimitExceededError``, with *path* and *column*, for more than
    ``MAX_VALUE_ITEMS`` items or ``MAX_VALUE_DEPTH`` levels. A value that
    contains itself raises it too.
    """
    items = 0

    def walk(value: object, depth: int) -> object:
        nonlocal items
        is_list = isinstance(value, (list, tuple))
        if not is_list and not isinstance(value, Mapping):
            return value
        if depth == MAX_VALUE_DEPTH:
            raise LimitExceededError(
                f"value nested more than {MAX_VALUE_DEPTH} deep", path=path, column=column
            )
        # Counted before the contents are read, so a long list is never copied.
        items += len(value)
        if items > MAX_VALUE_ITEMS:
            raise LimitExceededError(
                f"value has more than {MAX_VALUE_ITEMS} items", path=path, column=column
            )
        result = []
        for item in value if is_list else value.values():
            result.append(walk(item, depth + 1))
        return tuple(result) if is_list else value

    return walk(value, 0)


class _Evaluation:
    """One ``evaluate`` call: counts node visits and places errors."""

    def __init__(self, context: EvalContext, path: str) -> None:
        self._context = context
        self._path = path
        self._visits = 0

    def _error(self, message: str, node: Node) -> ExpressionEvalError:
        return ExpressionEvalError(message, path=self._path, column=node.column)

    def _limited(self, value: object, node: Node) -> object:
        return limited_value(value, path=self._path, column=node.column)

    def visit(self, node: Node) -> object:
        # One stack frame per level of the tree, so that a chain of
        # MAX_EVAL_NODES nodes stays within Python's recursion limit.
        self._visits += 1
        if self._visits > MAX_EVAL_NODES:
            raise LimitExceededError(
                f"more than {MAX_EVAL_NODES} nodes evaluated",
                path=self._path,
                column=node.column,
            )
        match node:
            case Literal():
                return node.value
            case Name():
                if node.name not in self._context.names:
                    raise self._error(f"unknown name '{node.name}'", node)
                return self._limited(self._context.names[node.name], node)
            case ListLiteral():
                items = []
                for item in node.items:
                    items.append(self.visit(item))
                return self._limited(items, node)
            case Attribute():
                return self._member(self.visit(node.target), node)
            case Call():
                function = QUERY_FUNCTIONS.get(node.name)
                if function is None:
                    raise self._error(f"unknown function '{node.name}'", node)
                if not function.min_args <= len(node.args) <= function.max_args:
                    raise self._error(f"wrong number of arguments for '{node.name}'", node)
                args = []
                for arg in node.args:
                    args.append(self.visit(arg))
                try:
                    return self._limited(function.call(self._context, *args), node)
                except ExpressionEvalError as error:
                    raise self._error(f"{node.name}: {error}", node) from error
            case Not():
                return not self._bool(self.visit(node.operand), "not", node)
            case BoolOp():
                deciding = node.op == "or"
                for operand in node.operands:
                    if self._bool(self.visit(operand), node.op, node) is deciding:
                        return deciding
                return not deciding
            case Compare():
                return self._compare(self.visit(node.left), self.visit(node.right), node)
            case Coalesce():
                left = self.visit(node.left)
                return self.visit(node.right) if left is None else left
        raise ExpressionEvalError("not an expression node", path=self._path)

    def _bool(self, value: object, op: str, node: Node) -> bool:
        if not isinstance(value, bool):
            raise self._error(f"'{op}' needs true or false", node)
        return value

    def _compare(self, left: object, right: object, node: Compare) -> bool:
        match node.op:
            case "==":
                return values_equal(left, right)
            case "!=":
                return not values_equal(left, right)
            case "in" | "not in":
                if right is not None and not isinstance(right, tuple):
                    raise self._error(f"'{node.op}' needs a list on the right", node)
                found = any(values_equal(left, item) for item in right or ())
                return found if node.op == "in" else not found
        if type(left) is not int or type(right) is not int:
            raise self._error(f"'{node.op}' needs two ints", node)
        match node.op:
            case "<":
                return left < right
            case "<=":
                return left <= right
            case ">":
                return left > right
            case ">=":
                return left >= right
        raise self._error(f"unknown operator '{node.op}'", node)

    def _member(self, target: object, node: Attribute) -> object:
        name = node.name
        if target is None:
            return None
        if isinstance(target, Card):
            return card_value(target, name)
        if isinstance(target, Player):
            match name:
                case "player_id":
                    return target.player_id
                case "username":
                    return target.username
                case "tags":
                    return self._limited(target.tags, node)
                case "hand_size":
                    return len(target.hand)
            raise self._error(f"a player has no '{name}'", node)
        if isinstance(target, Mapping):
            return self._limited(target.get(name), node)
        raise self._error(f"'.{name}' needs a card, a player or a mapping", node)


__all__ = [
    "MAX_EVAL_NODES",
    "MAX_VALUE_DEPTH",
    "MAX_VALUE_ITEMS",
    "EvalContext",
    "evaluate",
    "limited_value",
]

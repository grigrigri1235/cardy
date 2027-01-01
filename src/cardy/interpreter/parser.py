"""Recursive-descent parser for the rule expression language."""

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
from cardy.interpreter.errors import ExpressionSyntaxError, LimitExceededError
from cardy.interpreter.lexer import tokenize
from cardy.interpreter.tokens import IDENT, INT, KEYWORD, OP, STRING, Token

MAX_AST_DEPTH = 32

_COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
_CONSTANTS = {"true": True, "false": False, "null": None}

# A node together with its depth, which also counts pairs of parentheses.
_Parsed = tuple[Node, int]


def parse(source: str, *, path: str = "") -> Node:
    """Return the tree for ``source``."""
    tokens = tokenize(source, path=path)
    if not tokens:
        raise ExpressionSyntaxError("expression is empty", path=path, column=1)
    return _Parser(tokens, len(source) + 1, path).parse()


class _Parser:
    def __init__(self, tokens: tuple[Token, ...], end: int, path: str) -> None:
        self._tokens = tokens
        self._index = 0
        self._end = end
        self._path = path
        # Open "not", "(", "[" and calls. Bounds the recursion.
        self._nesting = 0

    def parse(self) -> Node:
        node, _ = self._or()
        if self._peek() is not None:
            raise self._unexpected("end of expression")
        return node

    # Token helpers

    def _peek(self) -> Token | None:
        if self._index < len(self._tokens):
            return self._tokens[self._index]
        return None

    def _accept(self, kind: str, value: str) -> Token | None:
        token = self._peek()
        if token is None or token.kind != kind or token.value != value:
            return None
        self._index += 1
        return token

    def _expect(self, kind: str, value: str) -> None:
        if self._accept(kind, value) is None:
            raise self._unexpected(repr(value))

    def _unexpected(self, expected: str) -> ExpressionSyntaxError:
        token = self._peek()
        found = "end of expression" if token is None else repr(token.value)
        return ExpressionSyntaxError(
            f"expected {expected}, found {found}",
            path=self._path,
            column=self._end if token is None else token.column,
        )

    # Depth

    def _too_deep(self, column: int) -> LimitExceededError:
        return LimitExceededError(
            f"expression is deeper than {MAX_AST_DEPTH}",
            path=self._path,
            column=column,
        )

    def _node(self, node: Node, *child_depths: int) -> _Parsed:
        depth = 1 + max(child_depths, default=0)
        if depth > MAX_AST_DEPTH:
            raise self._too_deep(node.column)
        return node, depth

    def _enter(self, column: int) -> None:
        self._nesting += 1
        if self._nesting > MAX_AST_DEPTH:
            raise self._too_deep(column)

    # Grammar, lowest precedence first

    def _or(self) -> _Parsed:
        return self._bool_op("or", self._and)

    def _and(self) -> _Parsed:
        return self._bool_op("and", self._not)

    def _bool_op(self, op, operand) -> _Parsed:
        parsed = [operand()]
        column = None
        while token := self._accept(KEYWORD, op):
            column = column or token.column
            parsed.append(operand())
        if column is None:
            return parsed[0]
        nodes, depths = zip(*parsed)
        return self._node(BoolOp(op, nodes, column), *depths)

    def _not(self) -> _Parsed:
        token = self._accept(KEYWORD, "not")
        if token is None:
            return self._comparison()
        self._enter(token.column)
        operand, depth = self._not()
        self._nesting -= 1
        return self._node(Not(operand, token.column), depth)

    def _comparison(self) -> _Parsed:
        left, left_depth = self._coalesce()
        token = self._peek()
        if token is None:
            return left, left_depth
        if token.kind == OP and token.value in _COMPARISONS:
            op = token.value
            self._index += 1
        elif self._accept(KEYWORD, "in"):
            op = "in"
        elif self._accept(KEYWORD, "not"):
            self._expect(KEYWORD, "in")
            op = "not in"
        else:
            return left, left_depth
        right, right_depth = self._coalesce()
        node = Compare(op, left, right, token.column)
        return self._node(node, left_depth, right_depth)

    def _coalesce(self) -> _Parsed:
        left, depth = self._postfix()
        while token := self._accept(OP, "??"):
            right, right_depth = self._postfix()
            left, depth = self._node(
                Coalesce(left, right, token.column), depth, right_depth
            )
        return left, depth

    def _postfix(self) -> _Parsed:
        node, depth = self._primary()
        while token := self._accept(OP, "."):
            name = self._peek()
            if name is None or name.kind != IDENT:
                raise self._unexpected("a name")
            self._index += 1
            node, depth = self._node(Attribute(node, name.value, token.column), depth)
        return node, depth

    def _primary(self) -> _Parsed:
        token = self._peek()
        if token is not None:
            self._index += 1
            if token.kind in (INT, STRING):
                return self._node(Literal(token.value, token.column))
            if token.kind == KEYWORD and token.value in _CONSTANTS:
                return self._node(Literal(_CONSTANTS[token.value], token.column))
            if token.kind == IDENT:
                if self._accept(OP, "(") is None:
                    return self._node(Name(token.value, token.column))
                args, depths = self._items(")", token.column)
                return self._node(Call(token.value, args, token.column), *depths)
            if token.kind == OP and token.value == "[":
                items, depths = self._items("]", token.column)
                return self._node(ListLiteral(items, token.column), *depths)
            if token.kind == OP and token.value == "(":
                self._enter(token.column)
                node, depth = self._or()
                self._expect(OP, ")")
                self._nesting -= 1
                if depth >= MAX_AST_DEPTH:
                    raise self._too_deep(token.column)
                return node, depth + 1
            self._index -= 1
        raise self._unexpected("a value")

    def _items(
        self, closer: str, column: int
    ) -> tuple[tuple[Node, ...], tuple[int, ...]]:
        """Parse comma-separated expressions up to ``closer``."""
        self._enter(column)
        parsed: list[_Parsed] = []
        if self._accept(OP, closer) is None:
            parsed.append(self._or())
            while self._accept(OP, ","):
                parsed.append(self._or())
            self._expect(OP, closer)
        self._nesting -= 1
        return tuple(n for n, _ in parsed), tuple(d for _, d in parsed)

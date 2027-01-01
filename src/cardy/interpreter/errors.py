"""Errors raised by the rule interpreter."""

from cardy.contracts.errors import EngineError


class InterpreterError(EngineError):
    """Base class. Carries the JSON path and the 1-based column, if known."""

    code: str = "RULE_ERROR"

    def __init__(
        self, message: str = "", *, path: str = "", column: int | None = None
    ) -> None:
        self.path = path
        self.column = column
        where = [path] if path else []
        if column is not None:
            where.append(f"column {column}")
        if where:
            message = f"{message} ({', '.join(where)})"
        super().__init__(message)


class ExpressionSyntaxError(InterpreterError):
    """The text of an expression is not valid."""


class ExpressionEvalError(InterpreterError):
    """An expression could not be evaluated."""


class LimitExceededError(InterpreterError):
    """An interpreter limit was passed."""


class EffectError(InterpreterError):
    """A primitive could not do its job."""


__all__ = [
    "EffectError",
    "ExpressionEvalError",
    "ExpressionSyntaxError",
    "InterpreterError",
    "LimitExceededError",
]

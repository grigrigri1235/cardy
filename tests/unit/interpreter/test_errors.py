import pytest

from cardy.contracts.errors import EngineError
from cardy.interpreter import errors

SUBCLASSES = [
    errors.ExpressionSyntaxError,
    errors.ExpressionEvalError,
    errors.LimitExceededError,
    errors.EffectError,
]


@pytest.mark.parametrize("cls", SUBCLASSES)
def test_hierarchy_and_code(cls):
    error = cls("bad")
    assert isinstance(error, errors.InterpreterError)
    assert isinstance(error, EngineError)
    assert error.code == "RULE_ERROR"
    assert (error.path, error.column) == ("", None)
    assert str(error) == "bad"


def test_message_contains_path_and_column():
    error = errors.ExpressionSyntaxError("bad", path="rules.a[0].when", column=7)
    assert error.path == "rules.a[0].when"
    assert error.column == 7
    assert "rules.a[0].when" in str(error)
    assert "column 7" in str(error)

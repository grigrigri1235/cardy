import ast
import copy
from dataclasses import dataclass
from pathlib import Path

import pytest

import cardy.interpreter
from cardy.engine.model import Card, Hand, Player
from cardy.interpreter import EvalContext, ExpressionEvalError, LimitExceededError, evaluate, parse
from cardy.interpreter.ast_nodes import Literal, Not


def run(source, **names):
    return evaluate(parse(source), EvalContext(names))


@pytest.mark.parametrize("source", ["false and (1 < 'a')", "true or (1 < 'a')", "1 ?? (1 < 'a')"])
def test_short_circuit_skips_the_rest(source):
    run(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("true and true and false", False),
        ("false or false or true", True),
        ("not false", True),
        ("true == 1", False),
        ("false != 0", True),
        ("[1, 'a'] == [1, 'a']", True),
        ("[true] == [1]", False),
        ("1 < 2", True),
        ("2 <= 2", True),
        ("3 > 4", False),
        ("-1 >= -1", True),
        ("1 in [1, 2]", True),
        ("true in [1]", False),
        ("1 not in [true]", True),
        ("1 in null", False),
        ("1 not in null", True),
        ("null ?? 2", 2),
        ("0 ?? 2", 0),
        ("null.x.y", None),
        ("[1, [2]]", (1, (2,))),
    ],
)
def test_operations(source, expected):
    result = run(source)
    assert result == expected and type(result) is type(expected)


@pytest.mark.parametrize(
    "source",
    [
        "1 and true",
        "true and 1",
        "null or true",
        "not null",
        "1 < 'a'",
        "'10' < '9'",
        "true < 2",
        "null >= 1",
        "'a' in 'abc'",
        "1 in 1",
        "nope",
        "nope()",
        "count()",
        "count([], [])",
        "'abc'.x",
        "[1].x",
        "true.x",
    ],
)
def test_type_and_name_errors(source):
    with pytest.raises(ExpressionEvalError):
        run(source)


def test_error_carries_path_and_column():
    with pytest.raises(ExpressionEvalError) as info:
        evaluate(parse("true and count(1) == 0"), EvalContext({}), path="rules.x")
    assert (info.value.path, info.value.column) == ("rules.x", 10)


@dataclass(frozen=True, slots=True)
class TaggedPlayer(Player):
    tags: tuple[str, ...] = ()


def test_member_access_on_card_player_and_mapping():
    names = {
        "card": Card("c1", {"color": "red"}),
        "player": TaggedPlayer("p1", "Ann", Hand((Card("c2"),)), ("passed",)),
        "vars": {"a": [1, 2]},
    }
    assert run("[card.card_id, card.color, card.size]", **names) == ("c1", "red", None)
    assert run(
        "[player.player_id, player.username, player.tags, player.hand_size]", **names
    ) == ("p1", "Ann", ("passed",), 1)
    assert run("vars.a", **names) == (1, 2)
    assert run("vars.missing", **names) is None


@pytest.mark.parametrize(
    "source",
    [
        "card.attributes.x.y",
        "card.to_dict",
        "card.attribute",
        "vars.get",
        "vars.keys",
    ],
)
def test_card_methods_and_mapping_methods_are_not_reachable(source):
    assert run(source, card=Card("c1"), vars={}) is None


@pytest.mark.parametrize("name", ["hand", "_private", "count", "cards"])
def test_other_player_members_are_errors(name):
    with pytest.raises(ExpressionEvalError):
        run(f"player.{name}", player=Player("p1", "Ann"))


def test_evaluation_leaves_the_context_unchanged():
    names = {"vars": {"a": [1, 2]}}
    before = copy.deepcopy(names)
    run("without(vars.a, 1)", **names)
    assert names == before


def test_node_limit():
    # a list literal of n items is n + 1 node visits
    assert len(run("[" + ",".join(["1"] * 511) + "]")) == 511
    with pytest.raises(LimitExceededError):
        run("[" + ",".join(["1"] * 512) + "]")


def test_node_limit_on_a_deep_tree():
    node = Literal(True)
    for _ in range(511):
        node = Not(node)
    assert evaluate(node, EvalContext({})) is False
    with pytest.raises(LimitExceededError):
        evaluate(Not(node), EvalContext({}))


def test_interpreter_never_calls_eval_exec_or_getattr():
    for source in Path(cardy.interpreter.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name):
                assert node.id not in {"eval", "exec", "getattr"}, source.name

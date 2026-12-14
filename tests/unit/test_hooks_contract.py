"""Rules hook signatures (#58)."""

from __future__ import annotations

import inspect
import typing

from cardy import contracts
from cardy.contracts import hooks

MEMBERS = ("validate_action", "apply_action", "next_turn", "check_end", "on_player_removed")


def _members(proto: type) -> set[str]:
    return {n for n, v in vars(proto).items() if inspect.isfunction(v) and not n.startswith("__")}


def test_protocol_has_the_five_hook_members() -> None:
    assert _members(hooks.RulesHooks) == set(MEMBERS)


def test_member_parameters() -> None:
    def params(name: str) -> list[str]:
        sig = inspect.signature(getattr(hooks.RulesHooks, name))
        return [p for p in sig.parameters if p != "self"]

    assert params("validate_action") == ["state", "action"]
    assert params("apply_action") == ["state", "action"]
    assert params("next_turn") == ["state", "action"]
    assert params("check_end") == ["state"]
    assert params("on_player_removed") == ["before", "after", "player_id"]


def test_callable_alias_arities() -> None:
    expected = {
        "ValidateActionHook": 2,
        "ApplyActionHook": 2,
        "NextTurnHook": 2,
        "CheckEndHook": 1,
        "PlayerRemovedHook": 3,
    }
    for name, arity in expected.items():
        args, _ret = typing.get_args(getattr(hooks, name))
        assert len(args) == arity, name


def test_object_with_all_members_is_rules_hooks() -> None:
    class Impl:
        def validate_action(self, state, action): ...
        def apply_action(self, state, action): ...
        def next_turn(self, state, action): ...
        def check_end(self, state): ...
        def on_player_removed(self, before, after, player_id): ...

    assert isinstance(Impl(), hooks.RulesHooks)
    assert not isinstance(object(), hooks.RulesHooks)


def test_names_exported_from_contracts_package() -> None:
    for name in hooks.__all__:
        assert getattr(contracts, name) is getattr(hooks, name)
        assert name in contracts.__all__

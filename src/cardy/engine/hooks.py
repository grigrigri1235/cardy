"""The set of rules hooks the engine runs, and the Sprint 1 default set (#73).

The hook signatures are defined in ``cardy.contracts.hooks``.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.contracts.hooks import (
    ApplyActionHook,
    CheckEndHook,
    NextTurnHook,
    PlayerRemovedHook,
    ValidateActionHook,
)
from cardy.engine import default_hooks


@dataclass(frozen=True, slots=True)
class HookSet:
    """The five hook callables for one game."""

    validate_action: ValidateActionHook
    apply_action: ApplyActionHook
    next_turn: NextTurnHook
    check_end: CheckEndHook
    on_player_removed: PlayerRemovedHook


DEFAULT_HOOKS = HookSet(
    validate_action=default_hooks.validate_action,
    apply_action=default_hooks.apply_action,
    next_turn=default_hooks.next_turn,
    check_end=default_hooks.check_end,
    on_player_removed=default_hooks.on_player_removed,
)

def _resolve(hook_name: str, spec: str) -> Callable[..., Any]:
    """Import ``module.path:callable`` and return the callable."""
    module_name, sep, attr_path = spec.strip().partition(":")
    module_name = module_name.strip()
    attr_path = attr_path.strip()
    if not sep or not module_name or not attr_path:
        raise InvalidConfigError(
            f"Hook '{hook_name}' must be a 'module.path:callable' string, got {spec!r}."
        )
    try:
        target: Any = importlib.import_module(module_name)
    except Exception as exc:  # any import-time failure is a bad config
        raise InvalidConfigError(
            f"Hook '{hook_name}': cannot import module {module_name!r}: {exc}"
        ) from exc
    for part in attr_path.split("."):
        try:
            target = getattr(target, part)
        except AttributeError as exc:
            raise InvalidConfigError(
                f"Hook '{hook_name}': {module_name!r} has no attribute {attr_path!r}."
            ) from exc
    if not callable(target):
        raise InvalidConfigError(f"Hook '{hook_name}': {spec!r} is not callable.")
    return target


def load_hooks(config: GameConfig) -> HookSet:
    """Build the hook set for *config* (#71).

    Start from ``DEFAULT_HOOKS`` and replace each hook named in
    ``config.hooks``. Raises ``InvalidConfigError`` naming the hook when its
    path is malformed, the module or attribute is missing, or the target is
    not callable.
    """
    hooks = DEFAULT_HOOKS
    for name, spec in (config.hooks or {}).items():
        hooks = replace(hooks, **{name: _resolve(name, spec)})
    return hooks


__all__ = ["DEFAULT_HOOKS", "HookSet", "load_hooks"]

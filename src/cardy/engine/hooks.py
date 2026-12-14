"""The set of rules hooks the engine runs, and the Sprint 1 default set (#73).

The hook signatures are defined in ``cardy.contracts.hooks``.
"""

from __future__ import annotations

from dataclasses import dataclass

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

__all__ = ["DEFAULT_HOOKS", "HookSet"]

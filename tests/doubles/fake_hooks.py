"""Test-only recording hooks, loaded by dotted path from a config.

Every hook appends its name to ``CALLS`` and then behaves like the Sprint 1
default hook, except where noted. ``reset()`` empties the log.
"""

from __future__ import annotations

from cardy.contracts.engine import ACTION_PASS, GameAction
from cardy.contracts.errors import InvalidActionError
from cardy.engine import default_hooks
from cardy.engine.model import GameState

CALLS: list[str] = []

NOT_CALLABLE = "not a function"


def reset() -> None:
    CALLS.clear()


def validate_action(state: GameState, action: GameAction) -> None:
    """Record, then allow a pass and any number of cards (unlike the default)."""
    CALLS.append("validate_action")


def validate_rejecting(state: GameState, action: GameAction) -> None:
    CALLS.append("validate_action")
    raise InvalidActionError("rejected by fake validate hook")


def apply_action(state: GameState, action: GameAction) -> GameState:
    CALLS.append("apply_action")
    if action.action_type == ACTION_PASS:
        return state
    return default_hooks.apply_action(state, action)


def apply_exploding(state: GameState, action: GameAction) -> GameState:
    CALLS.append("apply_action")
    raise InvalidActionError("apply hook failed")


def next_turn(state: GameState, action: GameAction) -> GameState:
    CALLS.append("next_turn")
    return default_hooks.next_turn(state, action)


def check_end(state: GameState) -> GameState:
    CALLS.append("check_end")
    return default_hooks.check_end(state)


def on_player_removed(before: GameState, after: GameState, player_id: str) -> GameState:
    CALLS.append("on_player_removed")
    return default_hooks.on_player_removed(before, after, player_id)

# DEPRECATED — remove in S3-G1
"""Signatures of the rules hooks a game can plug into the engine.

A game (for example President) supplies up to five hooks. The engine calls
them in a fixed order for every action (see ``cardy.engine.rules``). All hooks
are pure: they never change the state they receive, they return a new one.

Hook names are listed in ``cardy.contracts.config.HOOK_NAMES``. The state
types are the read-only boundary protocols, so a hook may receive any object
that satisfies ``GameStateProtocol``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from cardy.contracts.engine import GameAction, GameStateProtocol

ValidateActionHook = Callable[[GameStateProtocol, GameAction], None]
"""Raise ``InvalidActionError`` or ``InvalidCardError`` for an illegal move.

Never returns a state. Runs after the generic checks (phase, player, turn,
action type, card ids in hand).
"""

ApplyActionHook = Callable[[GameStateProtocol, GameAction], GameStateProtocol]
"""Move the cards, update ``custom_state`` and clear the table if needed.

Does not change the turn and does not check for the end of the game.
"""

NextTurnHook = Callable[[GameStateProtocol, GameAction], GameStateProtocol]
"""Set ``active_player_id`` after an action that did not end the game."""

CheckEndHook = Callable[[GameStateProtocol], GameStateProtocol]
"""Finish the game if an end condition holds, otherwise return it unchanged."""

PlayerRemovedHook = Callable[
    [GameStateProtocol, GameStateProtocol, str], GameStateProtocol
]
"""Fix sub-round state after a player left: ``(before, after, player_id)``.

``after`` is the state after the generic removal. Runs before ``check_end``.
"""


@runtime_checkable
class RulesHooks(Protocol):
    """The five hook points, as one object."""

    def validate_action(self, state: GameStateProtocol, action: GameAction) -> None: ...

    def apply_action(
        self, state: GameStateProtocol, action: GameAction
    ) -> GameStateProtocol: ...

    def next_turn(
        self, state: GameStateProtocol, action: GameAction
    ) -> GameStateProtocol: ...

    def check_end(self, state: GameStateProtocol) -> GameStateProtocol: ...

    def on_player_removed(
        self, before: GameStateProtocol, after: GameStateProtocol, player_id: str
    ) -> GameStateProtocol: ...


__all__ = [
    "ApplyActionHook",
    "CheckEndHook",
    "NextTurnHook",
    "PlayerRemovedHook",
    "RulesHooks",
    "ValidateActionHook",
]

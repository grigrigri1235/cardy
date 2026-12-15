"""Sprint 1 rules as hooks: the fallback for games without custom rules (#73).

A blank-card game plays one card per turn, cannot pass, and ends on the
generic end conditions in ``cardy.engine.rules``. These five functions give
exactly that behaviour, so a config without ``hooks`` plays like Sprint 1.
"""

from __future__ import annotations

from cardy.contracts.engine import ACTION_PASS, GameAction
from cardy.contracts.errors import InvalidActionError
from cardy.engine import rules
from cardy.engine.model import GameState


def validate_action(state: GameState, action: GameAction) -> None:
    """Reject a pass and a play of more than one card."""
    if action.action_type == ACTION_PASS:
        raise InvalidActionError("Passing is not allowed in this game.")
    if len(action.payload.get("card_ids", ())) != 1:
        raise InvalidActionError("Exactly one card must be played per turn.")


def apply_action(state: GameState, action: GameAction) -> GameState:
    """Move the one played card from the hand to the table.

    A pass has no cards, so it leaves the state unchanged. The default
    validate_action rejects it, but a config may override that.
    """
    if action.action_type == ACTION_PASS:
        return state
    return rules.move_cards_to_table(state, action.player_id, action.payload["card_ids"])


def next_turn(state: GameState, action: GameAction) -> GameState:
    """Pass the turn to the next player in seating order."""
    return rules.next_turn(state)


def check_end(state: GameState) -> GameState:
    """Apply the generic end conditions."""
    return rules.check_end(state)


def on_player_removed(before: GameState, after: GameState, player_id: str) -> GameState:
    """Nothing to fix: the generic removal is enough."""
    return after


__all__ = ["apply_action", "check_end", "next_turn", "on_player_removed", "validate_action"]

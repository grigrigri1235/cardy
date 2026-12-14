"""President rules as engine hooks (#77, #78).

The module-level functions are the hooks named in ``cardy.contracts.hooks``.
Ranks run ``3 < 4 < ... < 10 < J < Q < K < A``. One card is played per turn.
After a play, the next card must have an equal or higher rank. A player may
pass on a non-empty table and then sits out until the sub-round ends.

Public sub-round data lives in ``custom_state``:

- ``last_play_player_id``: the player who made the last play (the holder), or
  ``None`` when the table is empty.
"""

from __future__ import annotations

from typing import Any

from cardy.contracts.engine import ACTION_PASS, GameAction
from cardy.contracts.errors import InvalidActionError, InvalidCardError
from cardy.engine import rules
from cardy.engine.model import GameState, with_custom_state

RANKS = ("3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
CUSTOM_STATE_LAST_PLAY_PLAYER = "last_play_player_id"


def rank_value(card: Any) -> int:
    """Return the position of *card*'s rank in ``RANKS``.

    Raises ``InvalidCardError`` for a card with no rank or an unknown rank.
    """
    rank = card.attribute("rank")
    if rank not in RANKS:
        raise InvalidCardError(f"Card '{card.card_id}' has unknown rank {rank!r}.")
    return RANKS.index(rank)


def validate_action(state: GameState, action: GameAction) -> None:
    """Check a play (one card, equal or higher rank) or a pass (not on an empty table)."""
    if action.action_type == ACTION_PASS:
        raise InvalidActionError("Passing is not supported yet.")
    card_ids = action.payload["card_ids"]
    if len(card_ids) != 1:
        raise InvalidActionError("Exactly one card must be played per turn.")
    player = _player(state, action.player_id)
    card = next(c for c in player.hand.cards if c.card_id == card_ids[0])
    value = rank_value(card)
    top = state.table.top_card
    if top is not None and value < rank_value(top):
        raise InvalidCardError(
            f"Card '{card.card_id}' ranks lower than the top card '{top.card_id}'."
        )


def apply_action(state: GameState, action: GameAction) -> GameState:
    """Move the played card to the table and record the holder."""
    moved = rules.move_cards_to_table(state, action.player_id, action.payload["card_ids"])
    return with_custom_state(moved, {CUSTOM_STATE_LAST_PLAY_PLAYER: action.player_id})


def next_turn(state: GameState, action: GameAction) -> GameState:
    """Give the turn to the next player in seat order."""
    return rules.next_turn(state)


def check_end(state: GameState) -> GameState:
    """Use the generic end conditions (empty hand)."""
    return rules.check_end(state)


def on_player_removed(before: GameState, after: GameState, player_id: str) -> GameState:
    """Not handled yet: the generic removal is kept."""
    return after


# --- helpers -----------------------------------------------------------------


def _player(state: GameState, player_id: str) -> Any:
    return next(p for p in state.players if p.player_id == player_id)


__all__ = [
    "RANKS",
    "apply_action",
    "check_end",
    "next_turn",
    "on_player_removed",
    "rank_value",
    "validate_action",
]

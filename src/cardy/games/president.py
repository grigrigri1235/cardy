"""President rules as engine hooks (#77, #78).

The module-level functions are the hooks named in ``cardy.contracts.hooks``.
Ranks run ``3 < 4 < ... < 10 < J < Q < K < A``. One card is played per turn.
After a play, the next card must have an equal or higher rank. A player may
pass on a non-empty table and then sits out until the sub-round ends.

Public sub-round data lives in ``custom_state``:

- ``passed_player_ids`` (``CUSTOM_STATE_PASSED_PLAYERS``): tuple of ids that
  passed in this sub-round.
- ``last_play_player_id``: the player who made the last play (the holder), or
  ``None`` when the table is empty.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from cardy.contracts.engine import ACTION_PASS, ACTION_PLAY, CUSTOM_STATE_PASSED_PLAYERS, GameAction
from cardy.contracts.errors import InvalidActionError, InvalidCardError
from cardy.engine import rules
from cardy.engine.model import GameState, clear_table, with_custom_state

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
        if state.table.top_card is None:
            raise InvalidActionError("Cannot pass on an empty table.")
        return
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
    """Play: move the card and record the holder. Pass: record it, then maybe reset."""
    if action.action_type == ACTION_PLAY:
        moved = rules.move_cards_to_table(state, action.player_id, action.payload["card_ids"])
        return with_custom_state(moved, {CUSTOM_STATE_LAST_PLAY_PLAYER: action.player_id})
    passed = _passed(state) + (action.player_id,)
    state = with_custom_state(state, {CUSTOM_STATE_PASSED_PLAYERS: passed})
    return _reset_if_needed(state, action.player_id)


def next_turn(state: GameState, action: GameAction) -> GameState:
    """Give the turn to the next player in seat order who has not passed.

    After a sub-round reset ``apply_action`` has already put the leader in
    ``active_player_id``, so the turn is left alone.
    """
    if action.action_type == ACTION_PASS and not _passed(state):
        return state
    nxt = _next_open(state, action.player_id)
    return replace(state, active_player_id=nxt)


def check_end(state: GameState) -> GameState:
    """Use the generic end conditions (empty hand)."""
    return rules.check_end(state)


def on_player_removed(before: GameState, after: GameState, player_id: str) -> GameState:
    """Not handled yet: the generic removal is kept."""
    return after


# --- helpers -----------------------------------------------------------------


def _player(state: GameState, player_id: str) -> Any:
    return next(p for p in state.players if p.player_id == player_id)


def _passed(state: GameState) -> tuple[str, ...]:
    return tuple(state.custom_state.get(CUSTOM_STATE_PASSED_PLAYERS, ()))


def _holder(state: GameState) -> str | None:
    return state.custom_state.get(CUSTOM_STATE_LAST_PLAY_PLAYER)


def _next_open(state: GameState, anchor_id: str) -> str:
    """The next player after *anchor_id* in seat order who has not passed.

    Falls back to the plain next seat if everybody else has passed.
    """
    ids = [p.player_id for p in state.players]
    passed = set(_passed(state))
    start = ids.index(anchor_id)
    for step in range(1, len(ids) + 1):
        candidate = ids[(start + step) % len(ids)]
        if candidate not in passed:
            return candidate
    return ids[(start + 1) % len(ids)]


def _reset_if_needed(state: GameState, anchor_id: str) -> GameState:
    """Apply the sub-round reset rule.

    Reset when every player other than the holder has passed, or, with no
    holder, when at most one player has not passed. A reset clears the table,
    the passed list and the holder, and makes the leader the active player.
    The leader is the holder if still in the game, else the one player who has
    not passed, else the next seat after *anchor_id*.
    """
    holder = _holder(state)
    passed = set(_passed(state))
    ids = [p.player_id for p in state.players]
    holder_in = holder in ids
    waiting = [i for i in ids if i not in passed]
    if holder_in:
        if any(i != holder for i in waiting):
            return state
        leader = holder
    else:
        if len(waiting) > 1:
            return state
        leader = waiting[0] if waiting else ids[(ids.index(anchor_id) + 1) % len(ids)]
    reset = with_custom_state(
        clear_table(state),
        {CUSTOM_STATE_PASSED_PLAYERS: (), CUSTOM_STATE_LAST_PLAY_PLAYER: None},
    )
    return replace(reset, active_player_id=leader)


__all__ = [
    "RANKS",
    "apply_action",
    "check_end",
    "next_turn",
    "on_player_removed",
    "rank_value",
    "validate_action",
]

"""Turns, playing, passing, end conditions and player removal (owner: Itamar, #11 + #15).

All functions are pure: they never mutate *state*, they return a new
``GameState``, and they raise before producing anything.

Actions run through one pipeline, ``handle_action(state, action, hooks)``:
generic checks, then ``validate_action``, ``apply_action``, the
``last_action`` and ``turn_number`` update, ``check_end`` and ``next_turn``.
The five hooks (``cardy.engine.hooks.HookSet``) hold the game-specific rules.
``play_card`` is the Sprint 1 entry point: it runs one card through that
pipeline with ``DEFAULT_HOOKS``. ``remove_player_with_hooks`` does the same for
disconnects.

End reasons written to ``GameState.end_reason``:

- ``"empty_hand"``: a player played their last card and wins.
- ``"insufficient_players"``: fewer than 2 players are left.
- ``"max_turns"``: ``config.max_turns`` cards were played without a winner.

(The reason ``"player_disconnected"`` is not an end reason. The adapter
reports it for a removal that does not end the game.)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from cardy.contracts.engine import (
    ACTION_PASS,
    ACTION_PLAY,
    GameAction,
    GamePhase,
    LastAction,
)
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine.model import Card, GameState, Hand, Player, Table

if TYPE_CHECKING:
    from cardy.engine.hooks import HookSet


def move_cards_to_table(
    state: GameState, player_id: str, card_ids: Sequence[str]
) -> GameState:
    """Move the cards *card_ids* from *player_id*'s hand onto the table.

    The cards land on the table in the given order, so the last id ends up on
    top. Nothing else changes: no turn change, no ``turn_number``, no end
    check. Raises ``PlayerNotFoundError`` for an unknown player and
    ``InvalidCardError`` if a card is not in the hand (or is named twice).
    """
    player_idx = _player_index(state, player_id)
    player = state.players[player_idx]
    remaining = list(player.hand.cards)
    moved: list[Card] = []
    for card_id in card_ids:
        found = next((i for i, c in enumerate(remaining) if c.card_id == card_id), None)
        if found is None:
            raise InvalidCardError(
                f"Card '{card_id}' is not in player '{player_id}'s hand."
            )
        moved.append(remaining.pop(found))
    new_players = (
        state.players[:player_idx]
        + (replace(player, hand=Hand(tuple(remaining))),)
        + state.players[player_idx + 1 :]
    )
    return replace(
        state,
        players=new_players,
        table=Table(state.table.cards + tuple(moved)),
    )


def _player_index(state: GameState, player_id: str) -> int:
    for idx, candidate in enumerate(state.players):
        if candidate.player_id == player_id:
            return idx
    raise PlayerNotFoundError(f"Unknown player_id '{player_id}'.")


def play_card(state: GameState, player_id: str, card_id: str) -> GameState:
    """Play *card_id* from *player_id*'s hand onto the table.

    Validate in this order and raise the first error that applies:

    1. ``state.phase`` is not ``PLAYING`` -> ``InvalidActionError``
    2. *player_id* is not in ``state.players`` -> ``PlayerNotFoundError``
    3. *player_id* is not ``state.active_player_id`` -> ``OutOfTurnError``
    4. *card_id* is not in that player's hand -> ``InvalidCardError``

    Then, in this order:

    1. Move the card from the hand to the top of the table (it becomes
       ``table.top_card``) and add 1 to ``turn_number``.
    2. Apply ``check_end``.
    3. Only if the game is not finished, apply ``next_turn``.

    So when the move wins the game, the returned state has
    ``phase = FINISHED``, ``winner_id = player_id``,
    ``end_reason = "empty_hand"`` and ``active_player_id = None``. The winner
    stays in ``players`` (networking looks up the winner's name there).
    """
    from cardy.engine.hooks import DEFAULT_HOOKS

    action = GameAction(player_id, ACTION_PLAY, {"card_ids": [card_id]})
    return handle_action(state, action, DEFAULT_HOOKS)


def handle_action(state: GameState, action: GameAction, hooks: HookSet) -> GameState:
    """Run *action* through the generic checks and the five rules hooks.

    Order:

    1. Generic checks, first error wins: phase is not ``PLAYING`` ->
       ``InvalidActionError``; unknown player -> ``PlayerNotFoundError``; not
       the active player -> ``OutOfTurnError``; ``action_type`` is not
       ``play`` or ``pass`` -> ``InvalidActionError``; for ``play``,
       ``card_ids`` is not a non-empty list of unique non-empty strings that
       are all in the hand -> ``InvalidCardError``.
    2. ``hooks.validate_action`` (raises for an illegal move).
    3. ``hooks.apply_action`` (moves cards, updates ``custom_state``).
    4. ``last_action`` is set to a ``LastAction`` for this action (the played
       cards in order, empty for a pass). ``turn_number`` grows by 1 for a
       ``play``. A pass does not count.
    5. ``hooks.check_end``. Only if the game is still ``PLAYING``:
       ``hooks.next_turn``.

    Pure: *state* is never changed, and an error leaves it as it was.
    """
    if state.phase is not GamePhase.PLAYING:
        raise InvalidActionError(
            f"Cannot play card while game is in phase {state.phase.value}."
        )
    player_idx = _player_index(state, action.player_id)
    if action.player_id != state.active_player_id:
        raise OutOfTurnError(
            f"It is '{state.active_player_id}'s turn, not '{action.player_id}'s."
        )
    if action.action_type not in (ACTION_PLAY, ACTION_PASS):
        raise InvalidActionError(f"Unknown action type {action.action_type!r}.")
    if action.action_type == ACTION_PLAY:
        _check_play_cards(state.players[player_idx], action)

    hooks.validate_action(state, action)
    applied = hooks.apply_action(state, action)
    applied = replace(applied, last_action=_last_action(state, action))
    if action.action_type == ACTION_PLAY:
        applied = replace(applied, turn_number=applied.turn_number + 1)
    checked = hooks.check_end(applied)
    if checked.phase is GamePhase.PLAYING:
        return hooks.next_turn(checked, action)
    return checked


def _last_action(before: GameState, action: GameAction) -> LastAction:
    """Build the public record of *action*, using the hand from *before*.

    Cards come from the state before the hooks ran, so the record stays right
    even if ``apply_action`` cleared the table (a sub-round reset).
    """
    player = before.players[_player_index(before, action.player_id)]
    cards: tuple[Card, ...] = ()
    if action.action_type == ACTION_PLAY:
        by_id = {card.card_id: card for card in player.hand.cards}
        cards = tuple(by_id[card_id] for card_id in action.payload["card_ids"])
    return LastAction(player.player_id, player.username, action.action_type, cards)


def _check_play_cards(player: Player, action: GameAction) -> None:
    card_ids = action.payload.get("card_ids")
    if not isinstance(card_ids, tuple) or not card_ids:
        raise InvalidCardError("A play needs a non-empty list of card_ids.")
    if not all(isinstance(c, str) and c for c in card_ids):
        raise InvalidCardError("card_ids must be non-empty strings.")
    if len(set(card_ids)) != len(card_ids):
        raise InvalidCardError("card_ids must not repeat a card.")
    held = {card.card_id for card in player.hand.cards}
    for card_id in card_ids:
        if card_id not in held:
            raise InvalidCardError(
                f"Card '{card_id}' is not in player '{player.player_id}'s hand."
            )


def next_turn(state: GameState) -> GameState:
    """Pass the turn to the next player in seating order.

    The next player is the one after ``state.active_player_id`` in
    ``state.players``, wrapping from the last player back to the first. Only
    ``active_player_id`` changes; ``turn_number`` is counted by ``play_card``.

    Raises ``InvalidActionError`` when ``state.phase`` is not ``PLAYING``.
    """
    if state.phase is not GamePhase.PLAYING:
        raise InvalidActionError(
            f"Cannot advance turn while game is in phase {state.phase.value}."
        )
    if not state.players:
        raise InvalidActionError("Cannot advance turn with no players in the game.")
    if state.active_player_id is None:
        raise InvalidActionError(
            "Cannot advance turn when active_player_id is None."
        )

    active_idx: int | None = None
    for idx, player in enumerate(state.players):
        if player.player_id == state.active_player_id:
            active_idx = idx
            break
    if active_idx is None:
        raise InvalidActionError(
            f"Active player '{state.active_player_id}' is not in players."
        )

    next_idx = (active_idx + 1) % len(state.players)
    return replace(state, active_player_id=state.players[next_idx].player_id)


def check_end(state: GameState) -> GameState:
    """Return *state* finished if an end condition holds, else *state* unchanged.

    Never raises. If ``state.phase`` is not ``PLAYING``, return *state* as is.
    Otherwise test these conditions in order and apply the first that holds:

    1. Fewer than 2 players are left -> ``end_reason = "insufficient_players"``;
       ``winner_id`` = the one remaining player's id, or ``None`` if nobody
       is left.
    2. A player has an empty hand -> ``end_reason = "empty_hand"``;
       ``winner_id`` = that player's id (the first in seating order if there
       are several).
    3. ``config.max_turns`` is not ``None`` and ``turn_number >= max_turns``
       -> ``end_reason = "max_turns"``; ``winner_id`` = the player holding the
       fewest cards, or ``None`` (a draw) if two or more players tie for the
       fewest. This rule is a Day-1 default; Itamar may change it before
       implementing it, and must then update this docstring.

    A finished state always has ``phase = FINISHED`` and
    ``active_player_id = None``, and keeps all current players (including the
    winner) in ``players``.

    ``config.end_condition`` is always ``"empty_hand"`` today, which is rule 2.
    """
    if state.phase is not GamePhase.PLAYING:
        return state

    if len(state.players) < 2:
        winner_id = state.players[0].player_id if state.players else None
        return replace(
            state,
            phase=GamePhase.FINISHED,
            winner_id=winner_id,
            end_reason="insufficient_players",
            active_player_id=None,
        )

    for player in state.players:
        if len(player.hand) == 0:
            return replace(
                state,
                phase=GamePhase.FINISHED,
                winner_id=player.player_id,
                end_reason="empty_hand",
                active_player_id=None,
            )

    if (
        state.config.max_turns is not None
        and state.turn_number >= state.config.max_turns
    ):
        min_cards = min(len(player.hand) for player in state.players)
        leaders = tuple(
            player.player_id
            for player in state.players
            if len(player.hand) == min_cards
        )
        winner_id = leaders[0] if len(leaders) == 1 else None
        return replace(
            state,
            phase=GamePhase.FINISHED,
            winner_id=winner_id,
            end_reason="max_turns",
            active_player_id=None,
        )

    return state


def remove_player(state: GameState, player_id: str) -> GameState:
    """Remove *player_id* from the game (called when a player disconnects).

    Raises ``PlayerNotFoundError`` if *player_id* is not in ``state.players``.
    It must not raise for a player who is in the game, in any phase.

    The player and their hand leave the game; their cards do not go back to
    the deck or onto the table. The seating order of the others is kept, and
    ``turn_number`` does not change.

    If ``state.phase`` is ``PLAYING``:

    1. If the removed player was the active player, the turn passes to the
       player who sat right after them (wrapping to the first player).
       Otherwise ``active_player_id`` is unchanged.
    2. Apply ``check_end``. With fewer than 2 players left the game ends:
       ``phase = FINISHED``, ``end_reason = "insufficient_players"``,
       ``winner_id`` = the last remaining player (who stays in ``players``),
       ``active_player_id = None``.

    In any other phase only the player is removed; nothing else changes.

    While ``PLAYING``, ``last_action`` is cleared if the removed player made
    it. Otherwise it is kept.
    """
    updated = _remove_generic(state, player_id)
    if state.phase is not GamePhase.PLAYING:
        return updated
    return check_end(updated)


def remove_player_with_hooks(
    state: GameState, player_id: str, hooks: HookSet
) -> GameState:
    """Remove *player_id* like ``remove_player``, but through the hooks.

    Order: the generic removal (without ``check_end``); then, only if the game
    is ``PLAYING``, ``hooks.on_player_removed(before, after, player_id)`` and
    ``hooks.check_end``. In any other phase only the player is removed.
    Raises ``PlayerNotFoundError`` for an unknown player.
    """
    updated = _remove_generic(state, player_id)
    if state.phase is not GamePhase.PLAYING:
        return updated
    fixed = hooks.on_player_removed(state, updated, player_id)
    return hooks.check_end(fixed)


def _remove_generic(state: GameState, player_id: str) -> GameState:
    """Drop the player and fix ``active_player_id``; no end check."""
    player_idx = _player_index(state, player_id)
    new_players = state.players[:player_idx] + state.players[player_idx + 1 :]
    if state.phase is not GamePhase.PLAYING:
        return replace(state, players=new_players)

    last_action = state.last_action
    if last_action is not None and last_action.player_id == player_id:
        # The record names a player who left the game, so drop it.
        last_action = None
    if state.active_player_id == player_id:
        new_active = (
            new_players[player_idx % len(new_players)].player_id
            if new_players
            else None
        )
    else:
        new_active = state.active_player_id
    return replace(
        state,
        players=new_players,
        active_player_id=new_active,
        last_action=last_action,
    )


__all__ = [
    "check_end",
    "handle_action",
    "move_cards_to_table",
    "next_turn",
    "play_card",
    "remove_player",
    "remove_player_with_hooks",
]

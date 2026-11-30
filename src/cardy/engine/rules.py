"""Turns, playing a card, end conditions and player removal (owner: Itamar, #11 + #15).

Day-1 contract stubs: the signatures and docstrings are agreed, the bodies are
not written yet. All functions are pure: they never mutate *state*, they
return a new ``GameState``, and they raise before producing anything.

End reasons written to ``GameState.end_reason``:

- ``"empty_hand"``: a player played their last card and wins.
- ``"insufficient_players"``: fewer than 2 players are left.
- ``"max_turns"``: ``config.max_turns`` cards were played without a winner.

(The reason ``"player_disconnected"`` is not an end reason. The adapter
reports it for a removal that does not end the game.)
"""

from __future__ import annotations

from cardy.engine.model import GameState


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
    raise NotImplementedError("play_card is not implemented yet (Itamar, #15).")


def next_turn(state: GameState) -> GameState:
    """Pass the turn to the next player in seating order.

    The next player is the one after ``state.active_player_id`` in
    ``state.players``, wrapping from the last player back to the first. Only
    ``active_player_id`` changes; ``turn_number`` is counted by ``play_card``.

    Raises ``InvalidActionError`` when ``state.phase`` is not ``PLAYING``.
    """
    raise NotImplementedError("next_turn is not implemented yet (Itamar, #11).")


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
    raise NotImplementedError("check_end is not implemented yet (Itamar, #15).")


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
    """
    raise NotImplementedError("remove_player is not implemented yet (Itamar, #11).")


__all__ = ["check_end", "next_turn", "play_card", "remove_player"]

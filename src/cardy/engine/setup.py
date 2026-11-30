"""Game creation and dealing (owner: Udi, issue #6).

Day-1 contract stubs: the signatures and docstrings are agreed, the bodies are
not written yet. Both functions are pure: they never mutate their arguments
and they raise before producing anything.
"""

from __future__ import annotations

import random
from collections.abc import Sequence

from cardy.contracts.config import GameConfig
from cardy.engine.model import GameState


def create_game(config: GameConfig) -> GameState:
    """Return a new, not yet started game for *config*.

    The returned state has:

    - ``phase = GamePhase.LOBBY``
    - ``players = ()`` (players arrive in ``start_game``)
    - ``deck``: exactly ``config.deck_size`` blank cards in a fixed, unshuffled
      order, with unique non-numeric ids ``f"card-{i:03d}"`` for ``i`` from 1:
      ``"card-001"``, ``"card-002"``, ... (a deck over 999 cards continues
      with ``"card-1000"``)
    - an empty ``table``
    - ``active_player_id = None``, ``winner_id = None``, ``turn_number = 0``,
      ``end_reason = None``
    """
    raise NotImplementedError("create_game is not implemented yet (Udi, #6).")


def start_game(
    state: GameState,
    players: Sequence[tuple[str, str]],
    rng: random.Random | None = None,
) -> GameState:
    """Seat *players*, shuffle, deal, and return the state in phase ``PLAYING``.

    *state* is the result of ``create_game``. *players* is a sequence of
    ``(player_id, username)`` pairs in turn order, exactly as the lobby hands
    them over. Use the ids as given: they are not always ``"player-1"``,
    ``"player-2"``, ... (the lobby keeps counting across rounds).

    *rng* is the only source of randomness. Shuffle with ``rng.shuffle`` on a
    copy of the deck; never use the module-level ``random`` functions and
    never read ``config.shuffle_seed`` here (the adapter turns the seed into
    *rng*). The same deck, players and rng seed must always give the same
    deal. ``rng=None`` means "use a fresh unseeded ``random.Random()``".

    Raises ``InvalidActionError`` (and returns nothing) when:

    - ``state.phase`` is not ``LOBBY``;
    - the number of players is below ``config.min_players`` or above
      ``config.max_players``;
    - a ``player_id`` appears twice.

    The returned state has:

    - ``phase = GamePhase.PLAYING``
    - ``players``: one ``Player`` per pair, in the given order, each holding
      ``config.initial_hand_size`` cards dealt from the shuffled deck
    - ``deck``: the cards left after dealing
    - an empty ``table``
    - ``active_player_id`` = the first player's id
    - ``winner_id = None``, ``turn_number = 0``, ``end_reason = None``
    """
    raise NotImplementedError("start_game is not implemented yet (Udi, #6).")


__all__ = ["create_game", "start_game"]

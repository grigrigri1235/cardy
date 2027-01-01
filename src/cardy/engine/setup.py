"""Game creation and dealing (owner: Udi, issue #6).

Day-1 contract stubs: the signatures and docstrings are agreed, the bodies are
now implemented. Both functions are pure: they never mutate their arguments
and they raise before producing anything.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import InvalidActionError
from cardy.engine import rules
from cardy.engine.hooks import load_hooks
from cardy.engine.model import Card, Deck, GameState, Hand, Player, Table
from cardy.interpreter.runtime import RuleInterpreter


def create_game(config: GameConfig) -> GameState:
    """Return a new, not yet started game for *config*.

    The returned state has:

    - ``phase = GamePhase.LOBBY``
    - ``players = ()`` (players arrive in ``start_game``)
    - ``deck``: exactly ``config.deck_size`` cards in a fixed, unshuffled
      order (blank cards, or cards carrying the attributes of
      ``config.deck[i - 1]`` when the config defines a deck), with unique non-numeric ids ``f"card-{i:03d}"`` for ``i`` from 1:
      ``"card-001"``, ``"card-002"``, ... (a deck over 999 cards continues
      with ``"card-1000"``)
    - an empty ``table``
    - ``active_player_id = None``, ``winner_id = None``, ``turn_number = 0``,
      ``end_reason = None``
    """
    if not isinstance(config, GameConfig):
        raise TypeError(f"config must be a GameConfig, got {type(config).__name__}.")
    definitions = config.deck
    if definitions is None:
        cards = tuple(Card(f"card-{i:03d}") for i in range(1, config.deck_size + 1))
    else:
        cards = tuple(
            Card(f"card-{i:03d}", definition)
            for i, definition in enumerate(definitions, start=1)
        )
    deck = Deck(cards)
    return GameState(
        config=config,
        phase=GamePhase.LOBBY,
        players=(),
        deck=deck,
        table=Table(),
        active_player_id=None,
        winner_id=None,
        turn_number=0,
        end_reason=None,
    )


def start_game(
    state: GameState,
    players: Sequence[tuple[str, str]],
    rng: random.Random | None = None,
    interpreter: RuleInterpreter | None = None,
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
    - ``vars``: the start values from the rules of the interpreter
    - ``turn_direction = 1``, no player tags and no open choice

    Then the ``setup`` effects of the rules run (a ``set_turn`` there picks the
    first player) and ``public_state`` and ``available_actions`` are computed.
    ``interpreter=None`` means ``RuleInterpreter(state.config)``. If anything
    fails, *rng* is left as it was.
    """
    if not isinstance(state, GameState):
        raise TypeError(f"state must be a GameState, got {type(state).__name__}.")
    if state.phase is not GamePhase.LOBBY:
        phase_label = state.phase.value if isinstance(state.phase, GamePhase) else repr(state.phase)
        raise InvalidActionError(
            f"start_game requires a LOBBY state, got {phase_label}."
        )
    if rng is not None and not callable(getattr(rng, "shuffle", None)):
        raise TypeError(f"rng must be a random.Random instance or None, got {type(rng).__name__}.")
    if isinstance(players, (str, bytes, bytearray, memoryview, Mapping, AbstractSet)):
        raise TypeError("players must be a sequence of (player_id, username) pairs.")

    raw_players = tuple(players)
    num_players = len(raw_players)
    if not (state.config.min_players <= num_players <= state.config.max_players):
        raise InvalidActionError(
            f"Player count {num_players} is outside allowed range "
            f"[{state.config.min_players}, {state.config.max_players}]."
        )

    player_pairs: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    for entry in raw_players:
        if isinstance(entry, (str, bytes, bytearray, memoryview)) or not isinstance(entry, Sequence):
            raise InvalidActionError(
                "Each player entry must be a (player_id, username) pair."
            )
        if len(entry) != 2:
            raise InvalidActionError(
                f"Each player entry must have length 2, got {len(entry)}."
            )
        player_id, username = entry
        if not isinstance(player_id, str) or not player_id.strip():
            raise InvalidActionError("Each player_id must be a non-empty string.")
        if not isinstance(username, str) or not username.strip():
            raise InvalidActionError("Each username must be a non-empty string.")
        if player_id in seen_ids:
            raise InvalidActionError(f"Duplicate player_id '{player_id}'.")
        seen_ids.add(player_id)
        player_pairs.append((player_id, username))

    hand_size = state.config.initial_hand_size
    cards_needed = num_players * hand_size
    if len(state.deck.cards) < cards_needed:
        raise InvalidActionError(
            f"Deck has {len(state.deck.cards)} cards, but {cards_needed} are needed to deal."
        )

    active_rng = random.Random() if rng is None else rng
    rng_before = (
        active_rng.getstate() if isinstance(active_rng, random.Random) else None
    )
    cards = list(state.deck.cards)
    active_rng.shuffle(cards)

    seated_players = tuple(
        Player(
            player_id=player_id,
            username=username,
            hand=Hand(tuple(cards[i * hand_size : (i + 1) * hand_size])),
        )
        for i, (player_id, username) in enumerate(player_pairs)
    )
    remaining_deck = Deck(tuple(cards[cards_needed:]))

    dealt = GameState(
        config=state.config,
        phase=GamePhase.PLAYING,
        players=seated_players,
        deck=remaining_deck,
        table=Table(),
        active_player_id=seated_players[0].player_id,
        winner_id=None,
        turn_number=0,
        end_reason=None,
        turn_direction=1,
    )
    if interpreter is None and state.config.hooks:
        # Old hook path, removed with it in #135.
        return rules.with_hook_actions(dealt, load_hooks(state.config))
    try:
        if interpreter is None:
            interpreter = RuleInterpreter(state.config)
        return _run_setup(dealt, interpreter, active_rng)
    except Exception:
        if rng_before is not None:
            active_rng.setstate(rng_before)
        raise


def _run_setup(
    state: GameState, interpreter: RuleInterpreter, rng: random.Random
) -> GameState:
    state = replace(state, vars=interpreter.rules.get("vars", {}))
    effects = interpreter.rules.get("setup", ())
    if not effects:
        return rules.refresh_view(state, interpreter)
    result = interpreter.run(effects, state, rng=rng, path="rules.setup")
    state = result.state
    if result.plan is not None:
        state = replace(state, active_player_id=result.plan.target)
    state = rules.refresh_view(state, interpreter)
    rng.setstate(result.rng.getstate())
    return state


__all__ = ["create_game", "start_game"]

"""Adapter that exposes the pure engine functions as a ``GameEngineProtocol``.

Networking talks to one long-lived engine object; the engine itself is a set
of pure functions on immutable ``GameState`` values (``cardy.engine.setup``
and ``cardy.engine.rules``). ``EngineAdapter`` bridges the two: it holds "the
current state" and swaps it for the new state after each successful call.

Use it for hosting with::

    python -m cardy --engine-factory cardy.engine.adapter:make_engine

``EngineResult`` mapping (how a returned ``GameState`` becomes a result):

- ``state``     = the new ``GameState``
- ``game_over`` = ``state.phase is GamePhase.FINISHED``
- ``winner_id`` = ``state.winner_id`` (``None`` while playing, and for a draw)
- ``reason``    =
    - ``state.end_reason`` when this call ended the game (``"empty_hand"``,
      ``"insufficient_players"`` or ``"max_turns"``);
    - ``None`` for a played card that does not end the game;
    - ``"player_disconnected"`` for a removal that does not end the game
      (including a removal from a game that had already finished).
"""

from __future__ import annotations

import random
from collections.abc import Sequence

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    ACTION_PLAY,
    EngineResult,
    GameAction,
    GamePhase,
    PlayCardAction,
)
from cardy.contracts.errors import InvalidActionError, PlayerNotFoundError

# Import the modules, not the functions, so the functions are looked up at
# call time (tests replace them, and the stubs get replaced by real code).
from cardy.engine import rules, setup
from cardy.engine.hooks import DEFAULT_HOOKS
from cardy.engine.model import GameState

REASON_PLAYER_DISCONNECTED = "player_disconnected"


class EngineAdapter:
    """Stateful ``GameEngineProtocol`` wrapper around the pure engine functions.

    The adapter stores a new state only after the engine function returned
    it. If a function raises, the previous state stays in place, so a
    rejected move can never leave clients out of sync.

    Not thread-safe by itself: networking calls it under the router lock.
    """

    def __init__(self, config: GameConfig) -> None:
        if not isinstance(config, GameConfig):
            raise TypeError(
                f"config must be a GameConfig, got {type(config).__name__}."
            )
        self._config = config
        # Hooks from the config are loaded in a later change; until then every
        # config uses the Sprint 1 default set.
        self._has_hooks = getattr(config, "hooks", None) is not None
        self._hooks = DEFAULT_HOOKS
        self._started = False
        self._state = GameState(config=config, phase=GamePhase.LOBBY)

    def start_game(self, players: Sequence[tuple[str, str]]) -> GameState:
        """Build a brand-new game for *players* and make it the current state.

        Works from any phase: the state is rebuilt from the config on every
        call, so a second round on the same adapter (``--shutdown-mode RESET``)
        starts clean. Each call gets its own ``random.Random`` seeded with
        ``config.shuffle_seed``: with a seed every start deals the same cards,
        without one (``None``) every start is shuffled differently.
        """
        rng = random.Random(self._config.shuffle_seed)
        new_state = setup.start_game(setup.create_game(self._config), players, rng)
        self._state = new_state
        self._started = True
        return new_state

    def handle_action(self, action: PlayCardAction | GameAction) -> EngineResult:
        """Run *action* for ``action.player_id`` and report the outcome.

        Accepts a ``PlayCardAction`` or a ``GameAction`` (``play`` with
        ``card_ids``, or ``pass``). A ``PlayCardAction`` counts as a play of
        one card. Without custom hooks, a play of exactly one card runs
        ``rules.play_card`` (Sprint 1 path). Everything else goes to
        ``rules.handle_action``, where the default hooks reject a pass, a
        multi-card play and unknown types with ``InvalidActionError``. With
        custom hooks every action goes to ``rules.handle_action``.
        """
        if not self._started:
            raise InvalidActionError(
                f"Cannot play card while game is in phase {self._state.phase.value}."
            )
        game_action = _as_game_action(action)
        previous = self._state
        card_id = None if self._has_hooks else _single_card_id(game_action)
        if card_id is not None:
            new_state = rules.play_card(previous, game_action.player_id, card_id)
        else:
            new_state = rules.handle_action(previous, game_action, self._hooks)
        self._state = new_state
        return _to_result(previous, new_state, reason_if_not_ended=None)

    def remove_player(self, player_id: str) -> EngineResult:
        """Remove a (disconnected) player and report the outcome."""
        if not self._started:
            raise PlayerNotFoundError(f"Unknown player_id '{player_id}'.")
        previous = self._state
        if self._has_hooks:
            new_state = rules.remove_player_with_hooks(previous, player_id, self._hooks)
        else:
            new_state = rules.remove_player(previous, player_id)
        self._state = new_state
        return _to_result(
            previous, new_state, reason_if_not_ended=REASON_PLAYER_DISCONNECTED
        )

    def get_state(self) -> GameState:
        """Return the current state (an empty ``LOBBY`` state before the first start)."""
        return self._state


def _as_game_action(action: PlayCardAction | GameAction) -> GameAction:
    """Convert a ``PlayCardAction`` to the equivalent one-card ``GameAction``."""
    if isinstance(action, GameAction):
        return action
    return GameAction(action.player_id, ACTION_PLAY, {"card_ids": [action.card_id]})


def _single_card_id(action: GameAction) -> str | None:
    """Return the card id of a one-card play, or ``None`` for any other action."""
    if action.action_type != ACTION_PLAY:
        return None
    card_ids = action.payload.get("card_ids")
    if not isinstance(card_ids, tuple) or len(card_ids) != 1:
        return None
    card_id = card_ids[0]
    return card_id if isinstance(card_id, str) and card_id else None


def _to_result(
    previous: GameState,
    new_state: GameState,
    *,
    reason_if_not_ended: str | None,
) -> EngineResult:
    """Apply the ``EngineResult`` mapping described in the module docstring."""
    finished = new_state.phase is GamePhase.FINISHED
    ended_now = finished and previous.phase is not GamePhase.FINISHED
    return EngineResult(
        state=new_state,
        game_over=finished,
        winner_id=new_state.winner_id,
        reason=new_state.end_reason if ended_now else reason_if_not_ended,
    )


def make_engine(config: GameConfig) -> EngineAdapter:
    """Engine factory for ``--engine-factory cardy.engine.adapter:make_engine``."""
    return EngineAdapter(config)


__all__ = ["EngineAdapter", "REASON_PLAYER_DISCONNECTED", "make_engine"]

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
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidConfigError,
    PlayerNotFoundError,
)

# Import the modules, not the functions, so the functions are looked up at
# call time (tests replace them, and the stubs get replaced by real code).
from cardy.engine import rules, setup
from cardy.engine.hooks import load_hooks
from cardy.engine.model import GameState
from cardy.interpreter.runtime import RuleInterpreter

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
        self._hooks = load_hooks(config)
        self._has_hooks = bool(config.hooks)
        if self._has_hooks and config.rules is not None:
            raise InvalidConfigError("A config can't have both 'hooks' and 'rules'.")
        # Built once; None on the old hook path.
        self._interpreter = None if self._has_hooks else RuleInterpreter(config)
        self._rng = random.Random(config.shuffle_seed)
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
        new_state = setup.start_game(
            setup.create_game(self._config), players, rng, self._interpreter
        )
        self._state = new_state
        self._rng = rng
        self._started = True
        return new_state

    def handle_action(self, action: PlayCardAction | GameAction) -> EngineResult:
        """Run *action* for ``action.player_id`` and report the outcome.

        Accepts a ``PlayCardAction`` or a ``GameAction``. A ``PlayCardAction``
        counts as a play of one card. Everything goes to
        ``rules.handle_action``, with the interpreter of this game, or with
        the hooks for a config that has them.
        """
        if not self._started:
            raise InvalidActionError(
                f"Cannot play card while game is in phase {self._state.phase.value}."
            )
        game_action = _as_game_action(action)
        previous = self._state
        new_state = rules.handle_action(
            previous,
            game_action,
            self._hooks if self._has_hooks else self._interpreter,
            self._rng,
        )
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
            new_state = rules.remove_player(
                previous, player_id, self._interpreter, self._rng
            )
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

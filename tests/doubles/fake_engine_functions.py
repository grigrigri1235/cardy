"""Test-only working versions of the engine setup/rules functions.

``cardy.engine.setup`` and ``cardy.engine.rules`` start life as stubs. Tests of
the adapter and of the whole networking flow need functions that really deal
and play, so ``FakeEngineFunctions.install`` patches these stand-ins onto the
real modules for the duration of one test.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine import rules, setup
from cardy.engine.model import Card, Deck, GameState, Hand, Player, Table


class FakeEngineFunctions:
    """Minimal working stand-ins for cardy.engine.setup and cardy.engine.rules.

    They follow the behaviour written in the real functions' docstrings
    (without the ``max_turns`` rule) and record every call in ``calls`` and
    every rng passed to ``start_game`` in ``rngs``.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.rngs: list[random.Random | None] = []

    def create_game(self, config: GameConfig) -> GameState:
        self.calls.append(("create_game", config))
        deck = Deck(tuple(Card(f"card-{i:03d}") for i in range(1, config.deck_size + 1)))
        return GameState(config=config, phase=GamePhase.LOBBY, deck=deck)

    def start_game(
        self,
        state: GameState,
        players: Sequence[tuple[str, str]],
        rng: random.Random | None = None,
        interpreter: Any = None,
    ) -> GameState:
        self.calls.append(("start_game", state, tuple(players)))
        self.rngs.append(rng)
        if state.phase is not GamePhase.LOBBY:
            raise InvalidActionError("start_game needs a LOBBY state.")
        if not state.config.min_players <= len(players) <= state.config.max_players:
            raise InvalidActionError("Bad player count.")
        cards = list(state.deck.cards)
        (rng or random.Random()).shuffle(cards)
        size = state.config.initial_hand_size
        seated = tuple(
            Player(pid, name, Hand(tuple(cards[i * size : (i + 1) * size])))
            for i, (pid, name) in enumerate(players)
        )
        return replace(
            state,
            phase=GamePhase.PLAYING,
            players=seated,
            deck=Deck(tuple(cards[len(players) * size :])),
            active_player_id=seated[0].player_id,
        )

    def handle_action(
        self,
        state: GameState,
        action: GameAction,
        interpreter: Any = None,
        rng: random.Random | None = None,
    ) -> GameState:
        card_ids = action.payload.get("card_ids", ())
        if action.action_type != "play" or len(card_ids) != 1:
            raise InvalidActionError("Only one-card plays.")
        player_id, card_id = action.player_id, card_ids[0]
        self.calls.append(("handle_action", state, player_id, card_id))
        if state.phase is not GamePhase.PLAYING:
            raise InvalidActionError("Not playing.")
        ids = [p.player_id for p in state.players]
        if player_id not in ids:
            raise PlayerNotFoundError(player_id)
        if player_id != state.active_player_id:
            raise OutOfTurnError(player_id)
        idx = ids.index(player_id)
        player = state.players[idx]
        if card_id not in [c.card_id for c in player.hand.cards]:
            raise InvalidCardError(card_id)
        hand = Hand(tuple(c for c in player.hand.cards if c.card_id != card_id))
        players = state.players[:idx] + (replace(player, hand=hand),) + state.players[idx + 1 :]
        moved = replace(
            state,
            players=players,
            table=Table(state.table.cards + (Card(card_id),)),
            turn_number=state.turn_number + 1,
        )
        if len(hand) == 0:
            return replace(
                moved,
                phase=GamePhase.FINISHED,
                winner_id=player_id,
                end_reason="empty_hand",
                active_player_id=None,
            )
        return replace(moved, active_player_id=ids[(idx + 1) % len(ids)])

    def remove_player(
        self,
        state: GameState,
        player_id: str,
        interpreter: Any = None,
        rng: random.Random | None = None,
    ) -> GameState:
        self.calls.append(("remove_player", state, player_id))
        ids = [p.player_id for p in state.players]
        if player_id not in ids:
            raise PlayerNotFoundError(player_id)
        idx = ids.index(player_id)
        players = state.players[:idx] + state.players[idx + 1 :]
        removed = replace(state, players=players)
        if state.phase is not GamePhase.PLAYING:
            return removed
        if len(players) < 2:
            return replace(
                removed,
                phase=GamePhase.FINISHED,
                winner_id=players[0].player_id if players else None,
                end_reason="insufficient_players",
                active_player_id=None,
            )
        if state.active_player_id == player_id:
            return replace(removed, active_player_id=players[idx % len(players)].player_id)
        return removed

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Patch these fakes over the real setup/rules module functions."""
        monkeypatch.setattr(setup, "create_game", self.create_game)
        monkeypatch.setattr(setup, "start_game", self.start_game)
        monkeypatch.setattr(rules, "handle_action", self.handle_action)
        monkeypatch.setattr(rules, "remove_player", self.remove_player)


__all__ = ["FakeEngineFunctions"]

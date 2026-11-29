"""Lightweight boundary test doubles for testing #16-#33 without Core Engine logic."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    EngineResult,
    GamePhase,
    PlayCardAction,
)
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)


@dataclass(frozen=True, slots=True)
class FakeCard:
    """Minimal test card implementing CardProtocol."""

    card_id: str

    def to_dict(self) -> dict[str, Any]:
        return {"card_id": self.card_id}


class FakeHand:
    """Minimal test hand implementing HandProtocol."""

    def __init__(self, cards: Sequence[FakeCard] = ()) -> None:
        self._cards: list[FakeCard] = list(cards)

    @property
    def cards(self) -> tuple[FakeCard, ...]:
        return tuple(self._cards)

    def remove(self, card_id: str) -> FakeCard:
        for idx, card in enumerate(self._cards):
            if card.card_id == card_id:
                return self._cards.pop(idx)
        raise InvalidCardError(f"Card '{card_id}' is not in player's hand.")

    def __len__(self) -> int:
        return len(self._cards)


@dataclass(slots=True)
class FakePlayer:
    """Minimal test player implementing PlayerProtocol."""

    player_id: str
    username: str
    hand: FakeHand


class FakeTable:
    """Minimal test table pile implementing TableProtocol."""

    def __init__(self, cards: Sequence[FakeCard] = ()) -> None:
        self._cards: list[FakeCard] = list(cards)

    @property
    def cards(self) -> tuple[FakeCard, ...]:
        return tuple(self._cards)

    @property
    def top_card(self) -> FakeCard | None:
        return self._cards[-1] if self._cards else None

    def push(self, card: FakeCard) -> None:
        self._cards.append(card)


@dataclass(frozen=True, slots=True)
class FakeGameState:
    """Immutable snapshot implementing GameStateProtocol."""

    phase: GamePhase
    players: tuple[FakePlayer, ...]
    table: FakeTable
    active_player_id: str | None
    winner_id: str | None


class FakeGameEngine:
    """Deterministic fake engine implementing GameEngineProtocol for Networking/UI tests."""

    def __init__(
        self,
        config: GameConfig | None = None,
        *,
        hands: Mapping[str, Sequence[str]] | None = None,
        cards_per_player: int | None = None,
    ) -> None:
        self._config = config
        self._preset_hands = {
            pid: [FakeCard(cid) for cid in cids]
            for pid, cids in (hands or {}).items()
        }
        if cards_per_player is not None:
            self._cards_per_player = cards_per_player
        elif config is not None:
            self._cards_per_player = config.initial_hand_size
        else:
            self._cards_per_player = 3

        self._phase: GamePhase = GamePhase.LOBBY
        self._players: list[FakePlayer] = []
        self._table: FakeTable = FakeTable()
        self._active_player_id: str | None = None
        self._winner_id: str | None = None

    def _snapshot(self) -> FakeGameState:
        # Snapshot hands & table so previously returned states remain stable
        players_copy = tuple(
            FakePlayer(
                player_id=p.player_id,
                username=p.username,
                hand=FakeHand(p.hand.cards),
            )
            for p in self._players
        )
        return FakeGameState(
            phase=self._phase,
            players=players_copy,
            table=FakeTable(self._table.cards),
            active_player_id=self._active_player_id,
            winner_id=self._winner_id,
        )

    def start_game(self, players: Sequence[tuple[str, str]]) -> FakeGameState:
        if self._phase != GamePhase.LOBBY:
            raise InvalidActionError(
                f"Cannot start game in phase {self._phase.value}."
            )

        min_players = self._config.min_players if self._config else 2
        max_players = self._config.max_players if self._config else max(len(players), 2)
        if len(players) < min_players or len(players) > max_players:
            raise InvalidActionError(
                f"Player count {len(players)} outside allowed range [{min_players}, {max_players}]."
            )

        seen_ids: set[str] = set()
        initialized_players: list[FakePlayer] = []
        for p_idx, (player_id, username) in enumerate(players):
            if player_id in seen_ids:
                raise InvalidActionError(f"Duplicate player_id '{player_id}'.")
            seen_ids.add(player_id)

            if player_id in self._preset_hands:
                cards = list(self._preset_hands[player_id])
            else:
                cards = [
                    FakeCard(f"c-{p_idx}-{c_idx}")
                    for c_idx in range(self._cards_per_player)
                ]
            initialized_players.append(
                FakePlayer(
                    player_id=player_id,
                    username=username,
                    hand=FakeHand(cards),
                )
            )

        self._players = initialized_players
        self._table = FakeTable()
        self._phase = GamePhase.PLAYING
        self._active_player_id = self._players[0].player_id
        self._winner_id = None
        return self._snapshot()

    def handle_action(self, action: PlayCardAction) -> EngineResult:
        if self._phase != GamePhase.PLAYING:
            raise InvalidActionError(
                f"Cannot play card while game is in phase {self._phase.value}."
            )

        player_idx: int | None = None
        for idx, candidate in enumerate(self._players):
            if candidate.player_id == action.player_id:
                player_idx = idx
                break

        if player_idx is None:
            raise PlayerNotFoundError(f"Unknown player_id '{action.player_id}'.")

        if action.player_id != self._active_player_id:
            raise OutOfTurnError(
                f"It is '{self._active_player_id}'s turn, not '{action.player_id}'s."
            )

        player = self._players[player_idx]
        played_card = player.hand.remove(action.card_id)
        self._table.push(played_card)

        if len(player.hand) == 0:
            self._phase = GamePhase.FINISHED
            self._winner_id = player.player_id
            self._active_player_id = None
            return EngineResult(
                state=self._snapshot(),
                game_over=True,
                winner_id=self._winner_id,
                reason="empty_hand",
            )

        next_idx = (player_idx + 1) % len(self._players)
        self._active_player_id = self._players[next_idx].player_id
        return EngineResult(
            state=self._snapshot(),
            game_over=False,
            winner_id=None,
            reason=None,
        )

    def remove_player(self, player_id: str) -> EngineResult:
        removed_idx: int | None = None
        for idx, candidate in enumerate(self._players):
            if candidate.player_id == player_id:
                removed_idx = idx
                break

        if removed_idx is None:
            raise PlayerNotFoundError(f"Unknown player_id '{player_id}'.")

        was_active = self._active_player_id == player_id
        self._players.pop(removed_idx)

        if self._phase == GamePhase.PLAYING:
            if len(self._players) < 2:
                self._phase = GamePhase.FINISHED
                self._winner_id = self._players[0].player_id if self._players else None
                self._active_player_id = None
                return EngineResult(
                    state=self._snapshot(),
                    game_over=True,
                    winner_id=self._winner_id,
                    reason="insufficient_players",
                )

            if was_active:
                self._active_player_id = self._players[
                    removed_idx % len(self._players)
                ].player_id

            return EngineResult(
                state=self._snapshot(),
                game_over=False,
                winner_id=None,
                reason="player_disconnected",
            )

        return EngineResult(
            state=self._snapshot(),
            game_over=(self._phase == GamePhase.FINISHED),
            winner_id=self._winner_id,
            reason="player_disconnected",
        )

    def get_state(self) -> FakeGameState:
        return self._snapshot()


__all__ = [
    "FakeCard",
    "FakeGameEngine",
    "FakeGameState",
    "FakeHand",
    "FakePlayer",
    "FakeTable",
]

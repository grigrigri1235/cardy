"""Lightweight boundary test doubles for testing #16-#33 without Core Engine logic."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    ACTION_PASS,
    ACTION_PLAY,
    CUSTOM_STATE_PASSED_PLAYERS,
    AvailableAction,
    EngineResult,
    GameAction,
    GamePhase,
    LastAction,
    PendingChoice,
    PlayCardAction,
    freeze_custom_state,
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
    attributes: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def to_dict(self) -> dict[str, Any]:
        return {"card_id": self.card_id, **self.attributes}


def wire_card(card_id: str, **attributes: Any) -> dict[str, Any]:
    """The ``STATE_UPDATE`` form of a card when there is no ``card_display``."""
    text = " ".join(str(v) for v in attributes.values()) or card_id
    return {
        "card_id": card_id,
        "attributes": attributes,
        "display": {
            "corner_label": str(next(iter(attributes.values()), card_id)),
            "center_symbol": "",
            "short_label": text,
            "label": text,
            "accent_hex": "#1e1915",
            "badge_pills": [],
        },
    }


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
    tags: tuple[str, ...] = ()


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
    last_action: LastAction | None = None
    custom_state: Mapping[str, Any] = field(
        default_factory=lambda: freeze_custom_state({CUSTOM_STATE_PASSED_PLAYERS: ()})
    )
    public_state: Mapping[str, Any] = field(
        default_factory=lambda: freeze_custom_state(
            {"draw_pile_count": None, "turn_direction": 1, "fields": {}}
        )
    )
    available_actions: tuple[AvailableAction, ...] = ()
    pending_choice: PendingChoice | None = None
    card_display: Mapping[str, Any] | None = None
    game_name: str = "cardy"


class FakeGameEngine:
    """Deterministic fake engine implementing GameEngineProtocol for Networking/UI tests."""

    def __init__(
        self,
        config: GameConfig | None = None,
        *,
        hands: Mapping[str, Sequence[str]] | None = None,
        cards_per_player: int | None = None,
        card_attributes: Mapping[str, Mapping[str, Any]] | None = None,
        card_display: Mapping[str, Any] | None = None,
    ) -> None:
        self._card_display = card_display
        self._card_attributes = {
            cid: dict(attrs) for cid, attrs in (card_attributes or {}).items()
        }
        self._config = config
        self._preset_hands = {
            pid: [self._make_card(cid) for cid in cids]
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
        self._passed: set[str] = set()
        self._last_action: LastAction | None = None

    def _make_card(self, card_id: str) -> FakeCard:
        return FakeCard(card_id, self._card_attributes.get(card_id, {}))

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
            last_action=self._last_action,
            available_actions=self._available_actions(),
            card_display=self._card_display,
            custom_state=freeze_custom_state(
                {
                    CUSTOM_STATE_PASSED_PLAYERS: tuple(
                        p.player_id for p in self._players if p.player_id in self._passed
                    )
                }
            ),
        )

    def _available_actions(self) -> tuple[AvailableAction, ...]:
        for player in self._players:
            if player.player_id == self._active_player_id:
                ids = tuple(card.card_id for card in player.hand.cards)
                play = (
                    (AvailableAction(ACTION_PLAY, "Play", ids, 1, len(ids)),)
                    if ids
                    else ()
                )
                return (*play, AvailableAction(ACTION_PASS, "Pass"))
        return ()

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
                    self._make_card(f"c-{p_idx}-{c_idx}")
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
        self._passed = set()
        self._last_action = None
        return self._snapshot()

    def handle_action(self, action: PlayCardAction | GameAction) -> EngineResult:
        if self._phase != GamePhase.PLAYING:
            raise InvalidActionError(
                f"Cannot act while game is in phase {self._phase.value}."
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

        if isinstance(action, PlayCardAction):
            return self._play(player_idx, [action.card_id])

        if action.action_type == ACTION_PLAY:
            card_ids = list(action.payload.get("card_ids", ()))
            if not card_ids:
                raise InvalidActionError("Play requires at least one card id.")
            return self._play(player_idx, card_ids)
        if action.action_type == ACTION_PASS:
            return self._pass(player_idx)
        raise InvalidActionError(f"Unknown action type '{action.action_type}'.")

    def _play(self, player_idx: int, card_ids: Sequence[str]) -> EngineResult:
        player = self._players[player_idx]
        owned = {card.card_id for card in player.hand.cards}
        for card_id in card_ids:
            if card_id not in owned:
                raise InvalidCardError(f"Card '{card_id}' is not in player's hand.")
        played = tuple(player.hand.remove(card_id) for card_id in card_ids)
        for card in played:
            self._table.push(card)
        self._last_action = LastAction(
            player_id=player.player_id,
            username=player.username,
            action_type=ACTION_PLAY,
            cards=played,
        )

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

        self._active_player_id = self._next_unpassed_id(player_idx)
        return EngineResult(
            state=self._snapshot(),
            game_over=False,
            winner_id=None,
            reason=None,
        )

    def _pass(self, player_idx: int) -> EngineResult:
        if self._table.top_card is None:
            raise InvalidActionError("Cannot pass on an empty table.")
        passer = self._players[player_idx]
        self._passed.add(passer.player_id)
        self._last_action = LastAction(
            player_id=passer.player_id,
            username=passer.username,
            action_type=ACTION_PASS,
        )

        remaining = [p for p in self._players if p.player_id not in self._passed]
        if len(remaining) <= 1:
            # Every other active player has passed: the last player to play leads.
            self._table = FakeTable()
            self._passed = set()
            self._active_player_id = remaining[0].player_id if remaining else None
        else:
            self._active_player_id = self._next_unpassed_id(player_idx)
        return EngineResult(
            state=self._snapshot(),
            game_over=False,
            winner_id=None,
            reason=None,
        )

    def _next_unpassed_id(self, from_idx: int) -> str:
        count = len(self._players)
        for step in range(1, count + 1):
            candidate = self._players[(from_idx + step) % count]
            if candidate.player_id not in self._passed:
                return candidate.player_id
        return self._players[from_idx].player_id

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
    "wire_card",
]

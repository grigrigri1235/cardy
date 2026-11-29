"""Core Engine boundary protocols and value types.

Strictly defines interface contracts without any Core Engine implementation logic.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, runtime_checkable


class GamePhase(str, Enum):
    """Lifecycle phase of a game session."""

    LOBBY = "LOBBY"
    PLAYING = "PLAYING"
    FINISHED = "FINISHED"


@dataclass(frozen=True, slots=True)
class PlayCardAction:
    """Action issued by a player to play a card from their hand."""

    player_id: str
    card_id: str


@runtime_checkable
class CardProtocol(Protocol):
    """Minimal card contract exposed across the engine boundary.

    Implementations may optionally provide a ``to_dict() -> dict[str, Any]``
    method for custom serialization metadata.
    """

    @property
    def card_id(self) -> str: ...


@runtime_checkable
class HandProtocol(Protocol):
    """Minimal player hand contract."""

    @property
    def cards(self) -> Sequence[CardProtocol]: ...

    def __len__(self) -> int: ...


@runtime_checkable
class PlayerProtocol(Protocol):
    """Minimal player state contract."""

    @property
    def player_id(self) -> str: ...

    @property
    def username(self) -> str: ...

    @property
    def hand(self) -> HandProtocol: ...


@runtime_checkable
class TableProtocol(Protocol):
    """Minimal table/discard pile contract."""

    @property
    def cards(self) -> Sequence[CardProtocol]: ...

    @property
    def top_card(self) -> CardProtocol | None: ...


@runtime_checkable
class GameStateProtocol(Protocol):
    """Read-only snapshot contract of game state returned by an engine."""

    @property
    def phase(self) -> GamePhase: ...

    @property
    def players(self) -> Sequence[PlayerProtocol]: ...

    @property
    def table(self) -> TableProtocol: ...

    @property
    def active_player_id(self) -> str | None: ...

    @property
    def winner_id(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class EngineResult:
    """Outcome returned by engine state transitions."""

    state: GameStateProtocol
    game_over: bool = False
    winner_id: str | None = None
    reason: str | None = None


@runtime_checkable
class GameEngineProtocol(Protocol):
    """Boundary contract implemented by any pluggable Core Engine."""

    def start_game(self, players: Sequence[tuple[str, str]]) -> GameStateProtocol: ...

    def handle_action(self, action: PlayCardAction) -> EngineResult: ...

    def remove_player(self, player_id: str) -> EngineResult: ...

    def get_state(self) -> GameStateProtocol: ...


__all__ = [
    "CardProtocol",
    "EngineResult",
    "GameEngineProtocol",
    "GamePhase",
    "GameStateProtocol",
    "HandProtocol",
    "PlayCardAction",
    "PlayerProtocol",
    "TableProtocol",
]

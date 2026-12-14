"""Core Engine boundary protocols and value types.

Strictly defines interface contracts without any Core Engine implementation logic.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable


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


ACTION_PLAY = "play"
ACTION_PASS = "pass"

# Proposal: key of ``custom_state`` holding a sequence of passed player ids.
# This is the public sub-round state contract; to be agreed with other teams.
CUSTOM_STATE_PASSED_PLAYERS = "passed_player_ids"


def _deep_freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _deep_freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        try:
            return frozenset(_deep_freeze(v) for v in value)
        except TypeError as exc:
            raise TypeError(f"cannot freeze set item: {exc}") from exc
    try:
        hash(value)
    except TypeError:
        raise TypeError(
            f"cannot freeze unhashable mutable value of type {type(value).__name__}"
        ) from None
    return value


def freeze_custom_state(mapping: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return a deep-frozen, read-only copy of *mapping*.

    Mappings become ``MappingProxyType`` over a copy, lists and tuples become
    tuples, sets become frozensets, recursively. Other unhashable values
    (e.g. ``bytearray``) raise ``TypeError``. States expose ``custom_state`` as such a mapping.
    """
    return _deep_freeze(mapping)


@dataclass(frozen=True, slots=True)
class GameAction:
    """Unified action issued by a player.

    ``action_type`` is ``ACTION_PLAY`` or ``ACTION_PASS``. For play, ``payload``
    is ``{"card_ids": [str, ...]}`` (not empty, unique, non-empty strings).
    For pass, ``payload`` is ``{}``. The payload is deep-frozen on construction:
    mappings become read-only proxies over a copy, lists become tuples, sets become frozensets.
    """

    player_id: str
    action_type: str
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", freeze_custom_state(self.payload))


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
    """Read-only snapshot contract of game state returned by an engine.

    A state may also provide two optional attributes, read with ``getattr``
    and deliberately not part of this protocol:

    - ``last_action``: ``LastAction | None``.
    - ``custom_state``: a read-only mapping (for example
      ``types.MappingProxyType``) with public sub-round data. Producers must
      not expose a mutable mapping; ``freeze_custom_state`` builds one. ``CUSTOM_STATE_PASSED_PLAYERS`` names the
      key holding passed player ids.
    """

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
class LastAction:
    """Public record of the most recent action, for ``last_action`` in a state.

    ``cards`` holds the played cards (empty for a pass).
    """

    player_id: str
    username: str
    action_type: str
    cards: tuple[CardProtocol, ...] = ()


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

    def handle_action(self, action: PlayCardAction | GameAction) -> EngineResult: ...

    def remove_player(self, player_id: str) -> EngineResult: ...

    def get_state(self) -> GameStateProtocol: ...


__all__ = [
    "ACTION_PASS",
    "ACTION_PLAY",
    "CUSTOM_STATE_PASSED_PLAYERS",
    "CardProtocol",
    "EngineResult",
    "GameAction",
    "GameEngineProtocol",
    "GamePhase",
    "GameStateProtocol",
    "HandProtocol",
    "LastAction",
    "PlayCardAction",
    "PlayerProtocol",
    "TableProtocol",
]

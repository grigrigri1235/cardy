"""Core Engine boundary protocols and value types.

Strictly defines interface contracts without any Core Engine implementation logic.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable


class GamePhase(str, Enum):
    """Lifecycle phase of a game session."""

    LOBBY = "LOBBY"
    PLAYING = "PLAYING"
    FINISHED = "FINISHED"


# DEPRECATED — remove in S3-G1
@dataclass(frozen=True, slots=True)
class PlayCardAction:
    """Action issued by a player to play a card from their hand."""

    player_id: str
    card_id: str


# DEPRECATED — remove in S3-G1
ACTION_PLAY = "play"
# DEPRECATED — remove in S3-G1
ACTION_PASS = "pass"

# Proposal: key of ``custom_state`` holding a sequence of passed player ids.
# This is the public sub-round state contract; to be agreed with other teams.
# DEPRECATED — remove in S3-G1
CUSTOM_STATE_PASSED_PLAYERS = "passed_player_ids"

# Answers a ``PendingChoice``; the payload is ``{"choice_id": ..., "value": ...}``.
ACTION_CHOOSE = "choose"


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


def thaw(value: Any) -> Any:
    """Turn frozen mappings and tuples back into plain dicts and lists.

    Read-only mapping proxies cannot be pickled or deep-copied, so
    ``__reduce__`` methods pass plain containers to the constructor instead.
    """
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw(v) for v in value]
    return value


def _empty_mapping() -> Mapping[str, Any]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class AvailableAction:
    """One thing the holder may do now.

    ``max_cards`` of ``0`` means the action takes no cards. ``params_schema``
    maps a parameter name to its description; it is only frozen here and is
    checked when the config is loaded.
    """

    action_type: str
    label: str
    playable_card_ids: tuple[str, ...] = ()
    min_cards: int = 0
    max_cards: int = 0
    params_schema: Mapping[str, Mapping[str, Any]] = field(
        default_factory=_empty_mapping, hash=False
    )

    def __post_init__(self) -> None:
        if not self.action_type or not self.label:
            raise ValueError("AvailableAction needs a non-empty action_type and label.")
        if self.min_cards < 0 or self.max_cards < 0:
            raise ValueError("AvailableAction card counts must not be negative.")
        if self.max_cards < self.min_cards:
            raise ValueError("AvailableAction.max_cards must be >= min_cards.")
        object.__setattr__(self, "playable_card_ids", tuple(self.playable_card_ids))
        object.__setattr__(self, "params_schema", freeze_custom_state(self.params_schema))

    def __reduce__(self) -> tuple[Any, ...]:
        return (
            AvailableAction,
            (
                self.action_type,
                self.label,
                self.playable_card_ids,
                self.min_cards,
                self.max_cards,
                thaw(self.params_schema),
            ),
        )


@dataclass(frozen=True, slots=True)
class ChoiceOption:
    """One allowed answer to a ``PendingChoice``."""

    value: str
    label: str
    accent_hex: str | None = None

    def __post_init__(self) -> None:
        if not self.value or not self.label:
            raise ValueError("ChoiceOption needs a non-empty value and label.")


@dataclass(frozen=True, slots=True)
class PendingChoice:
    """A question that only ``player_id`` may answer; the prompt is public."""

    choice_id: str
    player_id: str
    prompt: str
    options: tuple[ChoiceOption, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", tuple(self.options))


@dataclass(frozen=True, slots=True)
class GameAction:
    """Unified action issued by a player.

    ``action_type`` is the ``action_type`` of an ``AvailableAction``, or
    ``ACTION_CHOOSE``. ``ACTION_PLAY`` and ``ACTION_PASS`` are the
    deprecated built-in types. For play, ``payload``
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

    @property
    def attributes(self) -> Mapping[str, Any]: ...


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

    @property
    def tags(self) -> Sequence[str]: ...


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

    The holder is ``pending_choice.player_id`` if a choice is open, otherwise
    ``active_player_id``. ``available_actions`` are the holder's only.
    ``public_state`` holds ``draw_pile_count`` (``None`` when the rules have no
    draw pile), ``turn_direction`` (``1`` or ``-1``) and ``fields``.

    A state may also provide ``custom_state``, read with ``getattr`` and not
    part of this protocol: a read-only mapping with public sub-round data.
    Producers must not expose a mutable mapping; ``freeze_custom_state`` builds
    one. ``CUSTOM_STATE_PASSED_PLAYERS`` names the key of passed player ids.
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

    @property
    def last_action(self) -> LastAction | None: ...

    @property
    def public_state(self) -> Mapping[str, Any]: ...

    @property
    def available_actions(self) -> Sequence[AvailableAction]: ...

    @property
    def pending_choice(self) -> PendingChoice | None: ...

    @property
    def card_display(self) -> Mapping[str, Any] | None: ...

    @property
    def game_name(self) -> str: ...


@dataclass(frozen=True, slots=True)
class LastAction:
    """Public record of the most recent action, for ``last_action`` in a state.

    ``cards`` holds the played cards (empty for a pass). ``summary`` and
    ``details`` are public: nothing secret may go in them.
    """

    player_id: str
    username: str
    action_type: str
    cards: tuple[CardProtocol, ...] = ()
    summary: str = ""
    details: Mapping[str, Any] = field(default_factory=_empty_mapping, hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "cards", tuple(self.cards))
        object.__setattr__(self, "details", freeze_custom_state(self.details))

    def __reduce__(self) -> tuple[Any, ...]:
        return (
            LastAction,
            (
                self.player_id,
                self.username,
                self.action_type,
                self.cards,
                self.summary,
                thaw(self.details),
            ),
        )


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
    "ACTION_CHOOSE",
    "ACTION_PASS",
    "ACTION_PLAY",
    "CUSTOM_STATE_PASSED_PLAYERS",
    "AvailableAction",
    "CardProtocol",
    "ChoiceOption",
    "EngineResult",
    "GameAction",
    "GameEngineProtocol",
    "GamePhase",
    "GameStateProtocol",
    "HandProtocol",
    "LastAction",
    "PendingChoice",
    "PlayCardAction",
    "PlayerProtocol",
    "TableProtocol",
]

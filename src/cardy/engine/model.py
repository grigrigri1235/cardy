"""Immutable data model of the Core Engine.

All types are frozen dataclasses that hold tuples, so a ``GameState`` can
never change after it is built. To "change" something, build a new object
with ``dataclasses.replace``::

    new_state = replace(state, phase=GamePhase.FINISHED, winner_id="player-2")

Always pass tuples (never lists) for the ``cards`` and ``players`` fields
(lists and other sequences are coerced to tuples on construction).

The types satisfy the boundary Protocols in ``cardy.contracts.engine``
(``CardProtocol``, ``HandProtocol``, ``PlayerProtocol``, ``TableProtocol``,
``GameStateProtocol``), so networking can serialize a ``GameState`` directly.
``Deck``, ``config``, ``turn_number`` and ``end_reason`` are engine-side
additions: the serializer never reads them, and the deck and the shuffle seed
must never be sent to clients.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, fields, replace
from typing import Any
from types import MappingProxyType

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    AvailableAction,
    GamePhase,
    LastAction,
    PendingChoice,
    freeze_custom_state,
    thaw,
)
from cardy.contracts.errors import PlayerNotFoundError

_UNSET: Any = object()
_NON_SEQUENCE_CONTAINERS = (str, bytes, bytearray, memoryview, Mapping, AbstractSet)


def _coerce_to_tuple(obj: object, field_name: str) -> None:
    """Store ``obj.<field_name>`` as a tuple (the list -> tuple guard).

    Lists and other ordered iterables are converted, so a frozen model object
    never holds a mutable container and stays hashable. String/byte buffers,
    mappings, and unordered sets are rejected.
    """
    value = getattr(obj, field_name)
    if isinstance(value, tuple):
        return
    if isinstance(value, _NON_SEQUENCE_CONTAINERS):
        raise TypeError(
            f"{type(obj).__name__}.{field_name} must be a tuple, not {type(value).__name__}."
        )
    object.__setattr__(obj, field_name, tuple(value))


@dataclass(frozen=True, slots=True)
class Card:
    """A card, identified by ``card_id`` and optional config-defined attributes.

    Card ids are non-numeric strings such as ``"card-001"``. An all-digit id
    would clash with the console UI, which lets a player pick a card by index.

    ``attributes`` holds string attributes such as ``{"rank": "10", "suit":
    "spades"}``. It is copied into a read-only mapping, so later changes to the
    caller's dict never reach the card. A blank card has no attributes.
    ``to_dict()`` returns ``{"card_id": ..., **attributes}``.
    """

    card_id: str
    attributes: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({}), hash=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.attributes, Mapping):
            raise TypeError(
                f"Card.attributes must be a mapping, not {type(self.attributes).__name__}."
            )
        copied = dict(self.attributes)
        for key, value in copied.items():
            if not isinstance(key, str) or not key:
                raise TypeError(f"Card attribute names must be non-empty strings, got {key!r}.")
            if key == "card_id":
                raise ValueError("Card attributes must not use the name 'card_id'.")
            if not isinstance(value, str):
                raise TypeError(
                    f"Card attribute '{key}' must be a string, not {type(value).__name__}."
                )
        object.__setattr__(self, "attributes", MappingProxyType(copied))

    def __reduce__(self) -> tuple[Any, ...]:
        # mappingproxy cannot be pickled or deep-copied; rebuild from a plain dict.
        return (Card, (self.card_id, dict(self.attributes)))

    def attribute(self, name: str, default: str | None = None) -> str | None:
        """Return the attribute *name*, or *default* when the card lacks it."""
        return self.attributes.get(name, default)

    def to_dict(self) -> dict[str, str]:
        """Return a JSON-friendly dict: ``card_id`` plus every attribute."""
        return {"card_id": self.card_id, **self.attributes}


@dataclass(frozen=True, slots=True)
class Hand:
    """The cards one player holds, in order."""

    cards: tuple[Card, ...] = ()

    def __post_init__(self) -> None:
        _coerce_to_tuple(self, "cards")

    def __len__(self) -> int:
        return len(self.cards)


@dataclass(frozen=True, slots=True)
class Player:
    """A seated player. ``player_id`` is assigned by the lobby, never by the engine."""

    player_id: str
    username: str
    hand: Hand = Hand()
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _coerce_to_tuple(self, "tags")


@dataclass(frozen=True, slots=True)
class Table:
    """The pile of played cards. The last card in ``cards`` is on top."""

    cards: tuple[Card, ...] = ()

    def __post_init__(self) -> None:
        _coerce_to_tuple(self, "cards")

    @property
    def top_card(self) -> Card | None:
        return self.cards[-1] if self.cards else None


@dataclass(frozen=True, slots=True)
class Deck:
    """The face-down cards not yet dealt. Host-side only; never sent to clients."""

    cards: tuple[Card, ...] = ()

    def __post_init__(self) -> None:
        _coerce_to_tuple(self, "cards")

    def __len__(self) -> int:
        return len(self.cards)


def _default_public_state() -> Mapping[str, Any]:
    return freeze_custom_state(
        {"draw_pile_count": None, "turn_direction": 1, "fields": {}}
    )


def _rebuild_game_state(values: dict[str, Any]) -> GameState:
    return GameState(**values)


@dataclass(frozen=True, slots=True)
class GameState:
    """Complete, immutable snapshot of one game.

    Fields:

    - ``config``: the ``GameConfig`` the game was created with.
    - ``phase``: ``LOBBY`` (created, not started), ``PLAYING`` or ``FINISHED``.
    - ``players``: seated players in turn order.
    - ``deck``: cards not dealt.
    - ``table``: cards played so far.
    - ``active_player_id``: whose turn it is; ``None`` unless ``PLAYING``.
    - ``winner_id``: set when ``FINISHED`` with a winner; ``None`` otherwise
      (also ``None`` for a finished game that ended in a draw).
    - ``turn_number``: how many cards have been played so far (0 at the start).
    - ``end_reason``: why the game finished (``"empty_hand"``,
      ``"insufficient_players"`` or ``"max_turns"``); ``None`` until ``FINISHED``.
    - ``custom_state``: read-only mapping of public sub-round data (for example
      the passed player ids). It is deep-frozen on construction and excluded
      from the hash. Change it with ``with_custom_state``.
    - ``last_action``: the most recent accepted action as a ``LastAction``, or
      ``None`` before the first one.
    - ``vars``: read-only mapping of the rule variables. It may hold secrets,
      so it is never sent to clients. Excluded from the hash.
    - ``turn_direction``: ``1`` or ``-1``, the direction of play.
    - ``public_state``: read-only public view (see ``GameStateProtocol``).
    - ``available_actions``: what the holder may do now.
    - ``pending_choice``: the open ``PendingChoice``, or ``None``.

    ``card_display`` and ``game_name`` are read from ``config``.
    """

    config: GameConfig
    phase: GamePhase
    players: tuple[Player, ...] = ()
    deck: Deck = Deck()
    table: Table = Table()
    active_player_id: str | None = None
    winner_id: str | None = None
    turn_number: int = 0
    end_reason: str | None = None
    custom_state: Mapping[str, Any] = field(
        default_factory=lambda: freeze_custom_state({}), hash=False
    )
    last_action: LastAction | None = None
    public_state: Mapping[str, Any] = field(
        default_factory=_default_public_state, hash=False
    )
    available_actions: tuple[AvailableAction, ...] = ()
    pending_choice: PendingChoice | None = None
    vars: Mapping[str, Any] = field(
        default_factory=lambda: freeze_custom_state({}), hash=False
    )
    turn_direction: int = 1

    @property
    def card_display(self) -> Mapping[str, Any] | None:
        return self.config.card_display

    @property
    def game_name(self) -> str:
        return self.config.game_name

    def __reduce__(self) -> tuple[Any, ...]:
        # mappingproxy cannot be pickled or deep-copied; rebuild the mappings
        # from plain containers (the constructor freezes them again).
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        values["custom_state"] = thaw(self.custom_state)
        values["public_state"] = thaw(self.public_state)
        values["vars"] = thaw(self.vars)
        return (_rebuild_game_state, (values,))

    def __post_init__(self) -> None:
        _coerce_to_tuple(self, "players")
        _coerce_to_tuple(self, "available_actions")
        object.__setattr__(self, "custom_state", freeze_custom_state(self.custom_state))
        object.__setattr__(self, "public_state", freeze_custom_state(self.public_state))
        object.__setattr__(self, "vars", freeze_custom_state(self.vars))


def with_custom_state(state: GameState, updates: Mapping[str, Any]) -> GameState:
    """Return a copy of *state* with *updates* merged into ``custom_state``.

    Existing keys not in *updates* are kept. The result is frozen again, so it
    is read-only. *state* is not changed.
    """
    return replace(state, custom_state={**state.custom_state, **updates})


def clear_table(state: GameState) -> GameState:
    """Return a copy of *state* with an empty table pile."""
    return replace(state, table=Table())


# --- test-state helpers --------------------------------------------------------


def _to_cards(items: Hand | Deck | Table | Iterable[Card | str]) -> tuple[Card, ...]:
    if isinstance(items, (Hand, Deck, Table)):
        return items.cards
    if isinstance(items, _NON_SEQUENCE_CONTAINERS):
        raise TypeError("Expected an iterable of Card or card_id strings, not a bare str/mapping/set.")
    converted: list[Card] = []
    for item in items:
        if isinstance(item, Card):
            converted.append(item)
        elif isinstance(item, str):
            converted.append(Card(item))
        else:
            raise TypeError(f"Expected Card or str card_id, got {type(item).__name__}.")
    return tuple(converted)


def _to_hand(items: Hand | Iterable[Card | str]) -> Hand:
    return items if isinstance(items, Hand) else Hand(_to_cards(items))


def _to_player(
    entry: Player | tuple[str, str] | tuple[str, str, Hand | Iterable[Card | str]],
) -> Player:
    if isinstance(entry, Player):
        return entry
    if isinstance(entry, _NON_SEQUENCE_CONTAINERS) or not isinstance(entry, Sequence):
        raise TypeError(
            "Each player in make_state must be a Player or a (player_id, username[, cards]) tuple."
        )
    if len(entry) == 2:
        pid, username = entry
        if not isinstance(pid, str) or not isinstance(username, str):
            raise TypeError("player_id and username in make_state must be strings.")
        return Player(pid, username, Hand())
    if len(entry) == 3:
        pid, username, hand_items = entry
        if not isinstance(pid, str) or not isinstance(username, str):
            raise TypeError("player_id and username in make_state must be strings.")
        return Player(pid, username, _to_hand(hand_items))
    raise ValueError(f"Player tuple in make_state must have length 2 or 3, got {len(entry)}.")


def with_hand(
    target: GameState | Player,
    player_id_or_cards: str | Hand | Iterable[Card | str],
    cards: Hand | Iterable[Card | str] | None = None,
) -> Any:
    """Return a copy of *target* (a ``Player`` or a ``GameState``) with a new hand.

    Call shapes (cards may be ``Card`` objects, card-id strings, or a ``Hand``):

    - ``with_hand(player, ["card-001", "card-002"])`` -> new ``Player``
    - ``with_hand(state, "player-4", ["card-001"])``  -> new ``GameState``

    Raises ``PlayerNotFoundError`` if *state* has no player with that id.
    """
    if isinstance(target, Player) and cards is None:
        return replace(target, hand=_to_hand(player_id_or_cards))
    if isinstance(target, GameState) and isinstance(player_id_or_cards, str) and cards is not None:
        player_id = player_id_or_cards
        if not any(p.player_id == player_id for p in target.players):
            raise PlayerNotFoundError(f"Unknown player_id {player_id!r}.")
        new_hand = _to_hand(cards)
        return replace(
            target,
            players=tuple(
                replace(p, hand=new_hand) if p.player_id == player_id else p
                for p in target.players
            ),
        )
    raise TypeError("Usage: with_hand(player, cards) or with_hand(state, player_id, cards).")


def make_state(
    *,
    config: GameConfig | None = None,
    phase: GamePhase = GamePhase.PLAYING,
    players: (
        Sequence[Player | tuple[str, str] | tuple[str, str, Hand | Iterable[Card | str]]] | None
    ) = None,
    deck: Deck | Iterable[Card | str] = (),
    table: Table | Iterable[Card | str] = (),
    active_player_id: Any = _UNSET,
    winner_id: str | None = None,
    turn_number: int = 0,
    end_reason: str | None = None,
    custom_state: Mapping[str, Any] | None = None,
    last_action: LastAction | None = None,
    vars: Mapping[str, Any] | None = None,
    turn_direction: int = 1,
    pending_choice: PendingChoice | None = None,
    available_actions: Sequence[AvailableAction] = (),
    public_state: Mapping[str, Any] | None = None,
    deck_size: int = 12,
    initial_hand_size: int = 2,
    min_players: int = 2,
    max_players: int = 4,
    max_turns: int | None = None,
    shuffle_seed: int | None = None,
) -> GameState:
    """Build a ``GameState`` for tests with sensible defaults (keyword-only).

    - ``config``: used as given; otherwise built from ``deck_size``,
      ``initial_hand_size``, ``min_players``, ``max_players``, ``max_turns``
      and ``shuffle_seed``.
    - ``players``: ``Player`` objects, ``(player_id, username)`` pairs, or
      ``(player_id, username, cards)`` triples. If omitted: no players in
      ``LOBBY``, otherwise two players ``player-1``/``player-2`` with two
      cards each.
    - ``deck`` / ``table``: a ``Deck`` / ``Table`` or an iterable of ``Card``
      objects or card-id strings.
    - ``active_player_id``: if omitted, the first player's id when ``PLAYING``
      and ``None`` otherwise. Pass ``None`` explicitly to force ``None``.
    - ``custom_state`` / ``last_action``: passed to the state as given
      (``custom_state`` defaults to an empty read-only mapping).
    - ``vars``, ``turn_direction``, ``pending_choice``, ``available_actions``
      and ``public_state``: passed as given, with the ``GameState`` defaults.
      Nothing is computed from the other arguments.
    """
    cfg = (
        config
        if config is not None
        else GameConfig(
            deck_size=deck_size,
            initial_hand_size=initial_hand_size,
            min_players=min_players,
            max_players=max_players,
            max_turns=max_turns,
            shuffle_seed=shuffle_seed,
        )
    )
    if players is None:
        seated: tuple[Player, ...] = (
            ()
            if phase is GamePhase.LOBBY
            else (
                Player("player-1", "Alice", _to_hand(("card-001", "card-002"))),
                Player("player-2", "Bob", _to_hand(("card-003", "card-004"))),
            )
        )
    else:
        if isinstance(players, _NON_SEQUENCE_CONTAINERS):
            raise TypeError("players in make_state must be a sequence of player specifications.")
        seated = tuple(_to_player(p) for p in players)
    if active_player_id is _UNSET:
        active_player_id = seated[0].player_id if phase is GamePhase.PLAYING and seated else None
    return GameState(
        config=cfg,
        phase=phase,
        players=seated,
        deck=deck if isinstance(deck, Deck) else Deck(_to_cards(deck)),
        table=table if isinstance(table, Table) else Table(_to_cards(table)),
        active_player_id=active_player_id,
        winner_id=winner_id,
        turn_number=turn_number,
        end_reason=end_reason,
        custom_state={} if custom_state is None else custom_state,
        last_action=last_action,
        vars={} if vars is None else vars,
        turn_direction=turn_direction,
        pending_choice=pending_choice,
        available_actions=available_actions,
        public_state=_default_public_state() if public_state is None else public_state,
    )


__all__ = [
    "Card",
    "Deck",
    "GameState",
    "Hand",
    "Player",
    "Table",
    "clear_table",
    "make_state",
    "with_custom_state",
    "with_hand",
]

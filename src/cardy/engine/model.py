"""Immutable data model of the Core Engine.

All types are frozen dataclasses that hold tuples, so a ``GameState`` can
never change after it is built. To "change" something, build a new object
with ``dataclasses.replace``::

    new_state = replace(state, phase=GamePhase.FINISHED, winner_id="player-2")

Always pass tuples (never lists) for the ``cards`` and ``players`` fields.

The types satisfy the boundary Protocols in ``cardy.contracts.engine``
(``CardProtocol``, ``HandProtocol``, ``PlayerProtocol``, ``TableProtocol``,
``GameStateProtocol``), so networking can serialize a ``GameState`` directly.
``Deck``, ``config``, ``turn_number`` and ``end_reason`` are engine-side
additions: the serializer never reads them, and the deck and the shuffle seed
must never be sent to clients.
"""

from __future__ import annotations

from dataclasses import dataclass

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase


@dataclass(frozen=True, slots=True)
class Card:
    """A blank card, identified only by ``card_id``.

    Card ids are non-numeric strings such as ``"card-001"``. An all-digit id
    would clash with the console UI, which lets a player pick a card by index.
    """

    card_id: str


@dataclass(frozen=True, slots=True)
class Hand:
    """The cards one player holds, in order."""

    cards: tuple[Card, ...] = ()

    def __len__(self) -> int:
        return len(self.cards)


@dataclass(frozen=True, slots=True)
class Player:
    """A seated player. ``player_id`` is assigned by the lobby, never by the engine."""

    player_id: str
    username: str
    hand: Hand = Hand()


@dataclass(frozen=True, slots=True)
class Table:
    """The pile of played cards. The last card in ``cards`` is on top."""

    cards: tuple[Card, ...] = ()

    @property
    def top_card(self) -> Card | None:
        return self.cards[-1] if self.cards else None


@dataclass(frozen=True, slots=True)
class Deck:
    """The face-down cards not yet dealt. Host-side only; never sent to clients."""

    cards: tuple[Card, ...] = ()

    def __len__(self) -> int:
        return len(self.cards)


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


__all__ = ["Card", "Deck", "GameState", "Hand", "Player", "Table"]

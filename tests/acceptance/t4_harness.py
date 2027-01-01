"""Shared helpers for the #136/#137 acceptance tests.

``RawPlayer`` is a plain socket, so tests can check the exact bytes a player got.
The state doubles carry secrets that no message may ever show.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GamePhase
from cardy.networking import CardyServer, GameSessionRouter, LobbyManager, ServerConfig

NAMES = ("Alice", "Bob", "Carol")
SECRETS = (
    "SECRETVARZ",
    "SECRETCUSTOMZ",
    "SECRETDECKZ",
    "SECRETTODICTZ",
    "918273645",
    "shuffle_seed",
    "custom_state",
)


class RawPlayer:
    """One TCP connection that keeps every byte the server sent."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
        self.raw = b""
        self._pending = b""

    def send(self, msg_type: str, payload: Any) -> None:
        frame = json.dumps({"type": msg_type, "payload": payload}) + "\n"
        self.sock.sendall(frame.encode())

    def action(self, action_type: Any, payload: Any = None) -> None:
        self.send("ACTION", {"action_type": action_type, "payload": payload})

    def next(self) -> dict[str, Any]:
        while b"\n" not in self._pending:
            try:
                chunk = self.sock.recv(65536)
            except TimeoutError:
                raise AssertionError("Expected another message from the server.") from None
            if not chunk:
                raise AssertionError("Server closed the connection; it should stay open.")
            self.raw += chunk
            self._pending += chunk
        line, self._pending = self._pending.split(b"\n", 1)
        return json.loads(line)

    def expect(self, msg_type: str) -> dict[str, Any]:
        message = self.next()
        assert message["type"] == msg_type, f"expected {msg_type}, got {message}"
        return message["payload"]

    def close(self) -> None:
        self.sock.close()


@contextmanager
def session(engine: Any, count: int = 3, game_name: str = "t4-game") -> Iterator[list[RawPlayer]]:
    """Server, router and *count* joined players; the lobby messages are read."""
    config = GameConfig(
        deck_size=52, initial_hand_size=3, min_players=2, max_players=4, game_name=game_name
    )
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    GameSessionRouter(server, engine, LobbyManager(config))
    players: list[RawPlayer] = []
    with server:
        try:
            for name in NAMES[:count]:
                player = RawPlayer(server.port)
                players.append(player)
                player.send("JOIN", {"username": name})
                player.expect("WELCOME")
            for player in players:
                while len(player.expect("LOBBY_UPDATE")["players"]) < count:
                    pass
            yield players
        finally:
            for player in players:
                player.close()


def start(players: list[RawPlayer]) -> list[dict[str, Any]]:
    players[0].send("START_GAME", {})
    return [p.expect("STATE_UPDATE") for p in players]


def assert_hidden(raw: bytes, tokens: Any, who: str) -> None:
    """No token in the raw bytes, and no key named ``deck`` in any message."""
    text = raw.decode()
    leaked = [token for token in tokens if token in text]
    assert not leaked, f"{who} received hidden data {leaked}"

    def keys(value: Any) -> Iterator[str]:
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from keys(item)

    for line in text.splitlines():
        assert "deck" not in set(keys(json.loads(line))), f"{who} got a 'deck' key: {line}"


def frozen(value: Any) -> Any:
    """Read-only form of nested dicts and lists, as a state holds them."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: frozen(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(frozen(v) for v in value)
    return value


def thawed(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: thawed(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [thawed(v) for v in value]
    return value


@dataclass
class Card:
    card_id: str
    attributes: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.attributes = frozen(self.attributes)

    def to_dict(self) -> dict[str, Any]:
        # The serializer must not use to_dict(); this would leak.
        return {"card_id": self.card_id, "private": "SECRETTODICTZ"}


@dataclass
class Hand:
    cards: tuple[Card, ...] = ()

    def __len__(self) -> int:
        return len(self.cards)


@dataclass
class Player:
    player_id: str
    username: str
    hand: Hand
    tags: tuple[str, ...] = ()


@dataclass
class Table:
    cards: tuple[Card, ...] = ()

    @property
    def top_card(self) -> Card | None:
        return self.cards[-1] if self.cards else None


def public(count: int | None = None, direction: int = 1, fields: Mapping | None = None) -> Any:
    return frozen(
        {"draw_pile_count": count, "turn_direction": direction, "fields": fields or {}}
    )


def hand_card(owner: int, index: int) -> Card:
    """Card with a unique id and attribute text, e.g. ``HIDID21Z`` / ``HIDFACE21Z``."""
    return Card(f"HIDID{owner}{index}Z", {"face": f"HIDFACE{owner}{index}Z"})


def hidden_from(viewer: int, count: int = 3) -> list[str]:
    """Tokens player *viewer* (1-based) must never receive."""
    tokens = list(SECRETS)
    for owner in range(1, count + 1):
        if owner != viewer:
            tokens += [f"HIDID{owner}", f"HIDFACE{owner}"]
    return tokens


@dataclass
class State:
    """A state with the #128 properties, plus secrets that must stay on the host."""

    players: tuple[Player, ...]
    phase: GamePhase = GamePhase.PLAYING
    table: Table = field(default_factory=Table)
    active_player_id: str | None = "player-1"
    winner_id: str | None = None
    last_action: Any = None
    public_state: Any = field(default_factory=public)
    available_actions: tuple[Any, ...] = ()
    pending_choice: Any = None
    card_display: Any = None
    game_name: str = "t4-game"
    vars: Any = field(default_factory=lambda: frozen({"v": "SECRETVARZ"}))
    custom_state: Any = field(default_factory=lambda: frozen({"c": "SECRETCUSTOMZ"}))
    deck: Any = field(default_factory=lambda: Table((Card("SECRETDECKZ"),)))
    shuffle_seed: int = 918273645


def make_state(count: int = 3, **changes: Any) -> State:
    players = tuple(
        Player(f"player-{n}", NAMES[n - 1], Hand((hand_card(n, 1), hand_card(n, 2))))
        for n in range(1, count + 1)
    )
    return State(players=players, **changes)


class ScriptedEngine:
    """Returns the given state and records the actions the router passes on.

    ``outcomes`` is consumed per action: an exception is raised, an
    ``EngineResult`` is returned. Afterwards the current state is returned.
    """

    def __init__(self, state: State | None = None, outcomes: tuple[Any, ...] = ()) -> None:
        self.state = state
        self.outcomes = list(outcomes)
        self.actions: list[Any] = []

    def start_game(self, players: Any) -> State:
        if self.state is None:
            self.state = make_state(len(players))
        return self.state

    def handle_action(self, action: Any) -> EngineResult:
        self.actions.append(action)
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return EngineResult(state=self.state)

    def remove_player(self, player_id: str) -> EngineResult:
        self.state.players = tuple(p for p in self.state.players if p.player_id != player_id)
        return EngineResult(state=self.state, reason="player_disconnected")

    def get_state(self) -> State:
        return self.state

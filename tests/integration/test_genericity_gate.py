"""FR10 genericity gate (#151): four games on one engine, serializer and payload schema.

One driver plays every game. It knows no game: it reads only the holder's
serialized ``STATE_UPDATE`` payload and picks the first thing the server offers.
The games are played both in one process and over real TCP.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.engine.adapter import make_engine
from cardy.networking import CardyClient
from cardy.networking.serializer import serialize_state_for_player
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.start_screen import host_game, join_game

CONFIGS = Path(__file__).resolve().parents[2] / "configs"
MAX_ACTIONS = 5000
SEED = 7
TCP_PLAYERS = 3
NAMES = ["Hana", "Omar", "Noa", "Dan"]
_TIMEOUT = 15.0

States = dict[str, dict[str, Any]]

STATE_KEYS = {
    "phase", "game_name", "active_player_id", "winner_id", "you", "players",
    "table", "zones", "public_state", "pending_choice", "last_action",
}
YOU_KEYS = {"player_id", "username", "hand", "available_actions"}
PLAYER_KEYS = {"player_id", "username", "card_count", "is_active", "tags"}
TABLE_KEYS = {"cards", "top_card", "count"}
PUBLIC_KEYS = {"draw_pile_count", "turn_direction", "fields"}
CHOICE_KEYS = {"choice_id", "player_id", "prompt", "options"}
OPTION_KEYS = {"value", "label", "accent_hex"}
ZONE_KEYS = {"zone_id", "label", "layout", "count", "top_card", "cards"}
FIELD_KEYS = {"key", "label", "value"}
LAST_KEYS = {"player_id", "username", "action_type", "cards", "summary", "details"}
CARD_KEYS = {"card_id", "attributes", "display"}
DISPLAY_KEYS = {
    "corner_label", "center_symbol", "short_label", "label", "accent_hex", "badge_pills",
}
ACTION_KEYS = {
    "action_type", "kind", "style", "label", "playable_card_ids", "min_cards", "max_cards",
    "params_schema", "choice_id", "options",
}


def pick_move(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The first thing the server offers to the viewer of *payload*."""
    choice = payload["pending_choice"]
    if choice is not None:
        assert choice["options"], "the chooser must be sent the choice options"
        return "choose", {
            "choice_id": choice["choice_id"],
            "value": choice["options"][0]["value"],
        }
    actions = payload["you"]["available_actions"]
    assert actions, f"the holder must be offered an action, last: {payload['last_action']}"
    action = actions[0]
    if action["kind"] == "simple":
        return action["action_type"], {}
    assert action["kind"] == "card_selection", f"unknown action kind: {action}"
    wanted = max(1, action["min_cards"])
    cards = action["playable_card_ids"][:wanted]
    assert len(cards) == wanted, f"action offered without enough playable cards: {action}"
    return action["action_type"], {"card_ids": cards}


def _keys(value: dict[str, Any], expected: set[str], where: str) -> None:
    assert set(value) == expected, (
        f"{where} keys: missing {sorted(expected - set(value))}, "
        f"extra {sorted(set(value) - expected)}"
    )


def _check_cards(cards: list[dict[str, Any]], where: str) -> None:
    for card in cards:
        _keys(card, CARD_KEYS, where)
        _keys(card["display"], DISPLAY_KEYS, f"{where}.display")


def _check_action(action: dict[str, Any]) -> None:
    assert action["style"] in {"primary", "secondary"}, f"unknown style: {action}"
    assert action["params_schema"] is None or action["params_schema"], (
        f"an empty params_schema is sent as null: {action}"
    )
    assert action["choice_id"] is None and action["options"] == [], action
    counts = (action["min_cards"], action["max_cards"])
    if action["kind"] == "simple":
        assert counts == (None, None), f"simple actions send null card counts: {action}"
    else:
        assert action["kind"] == "card_selection", f"unknown action kind: {action}"
        assert all(type(n) is int for n in counts), f"card counts must be ints: {action}"


def _check_zones(
    zones: list[dict[str, Any]], table: dict[str, Any], draw_pile_count: int | None
) -> None:
    expected = ["table_pile"]
    if draw_pile_count is not None:
        expected.insert(0, "draw_pile")
    assert [z["zone_id"] for z in zones] == expected, f"zones in order: {zones}"
    for zone in zones:
        _keys(zone, ZONE_KEYS, f"zones[{zone['zone_id']}]")
        assert zone["cards"] == [], "table cards are listed only in table.cards"
        if zone["zone_id"] == "draw_pile":
            assert zone["label"] == "Draw Pile" and zone["layout"] == "facedown"
            assert zone["count"] == draw_pile_count and zone["top_card"] is None
        else:
            assert zone["label"] == "Table Pile" and zone["layout"] == "stack"
            assert zone["count"] == table["count"]
            assert zone["top_card"] == table["top_card"]


def check_schema(payload: dict[str, Any]) -> None:
    json.dumps(payload)  # the payload must be sendable as it is
    _keys(payload, STATE_KEYS, "STATE_UPDATE")
    _keys(payload["you"], YOU_KEYS, "you")
    _check_cards(payload["you"]["hand"], "you.hand[]")
    for action in payload["you"]["available_actions"]:
        _keys(action, ACTION_KEYS, "available_actions[]")
        _check_action(action)
    for player in payload["players"]:
        _keys(player, PLAYER_KEYS, "players[]")
    table = payload["table"]
    _keys(table, TABLE_KEYS, "table")
    _check_cards(table["cards"], "table.cards[]")
    public = payload["public_state"]
    _keys(public, PUBLIC_KEYS, "public_state")
    for entry in public["fields"]:
        _keys(entry, FIELD_KEYS, "public_state.fields[]")
    _check_zones(payload["zones"], table, public["draw_pile_count"])
    if payload["pending_choice"] is not None:
        _keys(payload["pending_choice"], CHOICE_KEYS, "pending_choice")
        for option in payload["pending_choice"]["options"]:
            _keys(option, OPTION_KEYS, "pending_choice.options[]")
    if payload["last_action"] is not None:
        _keys(payload["last_action"], LAST_KEYS, "last_action")
        _check_cards(payload["last_action"]["cards"], "last_action.cards[]")


def synthetic_config() -> dict[str, Any]:
    """A game no code has heard of: cards with an ``element`` and a ``power``."""
    powers = [str(n) for n in range(1, 9)]
    return {
        "game_name": "elements",
        "deck_size": 24,
        "initial_hand_size": 4,
        "min_players": 2,
        "max_players": 4,
        "end_condition": "empty_hand",
        "max_turns": 200,
        "shuffle_seed": SEED,
        "deck": {"groups": [
            {"cartesian": {"element": ["fire", "water", "earth"], "power": powers}}
        ]},
        "rules": {
            "orderings": {"powers": powers},
            "setup": {"effects": [{"do": "deal_to_pile", "to": "table", "count": 1}]},
            "actions": {
                "play": {
                    "kind": "card_selection",
                    "style": "primary",
                    "label": "Play",
                    "past_tense": "played",
                    "min_cards": 1,
                    "max_cards": 1,
                    "validate": [{
                        "when": "top_card == null or card.element == top_card.element"
                        " or order_index('powers', card.power)"
                        " > order_index('powers', top_card.power)",
                        "error_type": "invalid_card",
                        "error_message": "Needs the same element or a higher power.",
                    }],
                    "effects": [{"do": "move_cards"}],
                },
                "draw": {
                    "kind": "simple",
                    "label": "Draw",
                    "past_tense": "drew a card",
                    "validate": [{
                        "when": "deck_count > 0 or table_count > 1",
                        "error_message": "There is no card to draw.",
                    }],
                    "effects": [{
                        "do": "draw_cards", "player": "player.id", "count": 1,
                        "auto_recycle": True, "keep_top": 1,
                    }],
                },
                "pass": {
                    "kind": "simple",
                    "label": "Pass",
                    "past_tense": "passed",
                    "validate": [{
                        "when": "deck_count == 0 and table_count <= 1",
                        "error_message": "A card can still be drawn.",
                    }],
                    "effects": [],
                },
            },
        },
    }


def _load(game: str) -> GameConfig:
    if game == "synthetic":
        return GameConfig.from_dict(synthetic_config())
    data = GameConfig.from_json_file(CONFIGS / f"{game}.json").to_dict()
    data["shuffle_seed"] = SEED
    return GameConfig.from_dict(data)


def next_message(client: CardyClient, *wanted: MessageType) -> WireMessage:
    """Wait for one of *wanted*; an unexpected ERROR fails the test."""
    deadline = time.monotonic() + _TIMEOUT
    while time.monotonic() < deadline:
        msg = client.receive(timeout=max(0.05, deadline - time.monotonic()))
        if msg is None:
            continue
        if msg.type in wanted:
            return msg
        if msg.type is MessageType.ERROR:
            raise AssertionError(f"Unexpected ERROR for {client.username!r}: {msg.payload}")
    raise AssertionError(f"Timed out waiting for {wanted} on {client.username!r}.")


def read_game_over(states: dict[CardyClient, dict[str, Any]]) -> dict[str, Any]:
    """Check each client's last state and take the ``GAME_OVER`` right after it."""
    for client, payload in states.items():
        assert payload["phase"] == "FINISHED", (
            f"the last state of {client.username!r} is not FINISHED: {payload['phase']}"
        )
        assert payload["active_player_id"] is None, "nobody holds the turn after the game"
        check_schema(payload)
    endings = []
    for client in states:
        msg = client.receive(timeout=_TIMEOUT)
        assert msg is not None and msg.type is MessageType.GAME_OVER, (
            f"GAME_OVER must directly follow the last state, {client.username!r} got: {msg}"
        )
        endings.append(msg.payload)
    assert all(e == endings[0] for e in endings), f"clients saw different endings: {endings}"
    return endings[0]


class Table:
    """The connected clients and the last payload each one received."""

    def __init__(self, clients: dict[str, CardyClient]) -> None:
        self.clients = clients
        self.states: States = {}
        self.over: dict[str, Any] | None = None

    @property
    def public(self) -> dict[str, Any]:
        return next(iter(self.states.values()))

    @property
    def holder(self) -> str:
        return self.public["active_player_id"]

    @property
    def seats(self) -> list[str]:
        return [p["player_id"] for p in self.public["players"]]

    def receive(self) -> None:
        replies = {
            pid: next_message(c, MessageType.STATE_UPDATE, MessageType.GAME_OVER)
            for pid, c in self.clients.items()
        }
        kinds = {m.type for m in replies.values()}
        assert len(kinds) == 1, f"clients got different message types: {kinds}"
        assert kinds == {MessageType.STATE_UPDATE}, "GAME_OVER came without a last state"
        self.states = {pid: m.payload for pid, m in replies.items()}
        if any(p["phase"] == "FINISHED" for p in self.states.values()):
            self.over = read_game_over({self.clients[pid]: p for pid, p in self.states.items()})
        else:
            for payload in self.states.values():
                check_schema(payload)

    def move(self) -> tuple[str, str, dict[str, Any]]:
        """Let the holder make the first offered move; return what was sent."""
        actor = self.holder
        action_type, data = pick_move(self.states[actor])
        self.clients[actor].send_action(action_type, data)
        self.receive()
        return actor, action_type, data


@contextmanager
def tcp_table(path: Path, players: int) -> Iterator[Table]:
    """A real server on a free port and real clients, with the game started."""
    host = host_game(
        path,
        NAMES[0],
        engine_factory=make_engine,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
        socket_timeout=0.05,
    )
    clients = [host.client]
    try:
        for name in NAMES[1:players]:
            clients.append(join_game(host.host, host.port, name).client)
        for c in clients:
            while len(next_message(c, MessageType.LOBBY_UPDATE).payload["players"]) != players:
                pass
        table = Table({c.player_id: c for c in clients})
        host.client.send_start_game()
        table.receive()
        yield table
    finally:
        for c in clients:
            c.close()
        if host.server is not None:
            host.server.stop()


@pytest.mark.parametrize("players", [2, 3, 4])
@pytest.mark.parametrize("game", ["sample", "president", "taki", "synthetic"])
def test_game_runs_to_finished_on_the_generic_stack(game: str, players: int) -> None:
    config = _load(game)
    engine = make_engine(config)
    ids = [f"p{i}" for i in range(1, players + 1)]
    engine.start_game([(pid, pid.upper()) for pid in ids])

    for _ in range(MAX_ACTIONS):
        state = engine.get_state()
        payloads = {pid: serialize_state_for_player(state, pid) for pid in ids}
        for payload in payloads.values():
            check_schema(payload)
            assert payload["game_name"] == config.game_name
        if state.phase is GamePhase.FINISHED:
            break
        holder = payloads[ids[0]]["active_player_id"]
        action_type, data = pick_move(payloads[holder])
        engine.handle_action(GameAction(holder, action_type, data))

    final = engine.get_state()
    assert final.phase is GamePhase.FINISHED, f"{game} not FINISHED in {MAX_ACTIONS} actions"
    assert final.end_reason in {"empty_hand", "max_turns"}


@pytest.mark.parametrize("game", ["sample", "president", "taki", "synthetic"])
def test_game_runs_to_finished_over_real_tcp(tmp_path: Path, game: str) -> None:
    config = _load(game)
    path = tmp_path / f"{game}.json"
    path.write_text(json.dumps(config.to_dict()), encoding="utf-8")
    with tcp_table(path, TCP_PLAYERS) as table:
        assert len(table.clients) == TCP_PLAYERS
        for _ in range(MAX_ACTIONS):
            for payload in table.states.values():
                assert payload["game_name"] == config.game_name
            table.move()
            if table.over is not None:
                break
        assert table.over is not None, f"{game} not FINISHED in {MAX_ACTIONS} actions"
        assert table.over["phase"] == "FINISHED"
        assert table.over["reason"] in {"empty_hand", "max_turns"}

"""Taki Core end to end over real TCP: real server, real clients (#151).

The players know no game. Every move comes from ``pick_move``, which takes the
first thing the server offers. Only the assertions know the Taki rules. Where a
situation depends on the shuffle, fixed seeds are tried until it shows up.
Small decks are built in a copy of ``configs/taki.json``; ``rules`` is never
changed.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.engine.adapter import make_engine
from cardy.networking import CardyClient
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.start_screen import host_game, join_game
from tests.integration.test_genericity_gate import check_schema, pick_move

CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "taki.json"
NAMES = ["Hana", "Omar", "Noa", "Dan"]
SEEDS = range(1, 21)
MAX_MOVES = 1000
_TIMEOUT = 5.0

States = dict[str, dict[str, Any]]


def _next(client: CardyClient, *wanted: MessageType) -> WireMessage:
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
            pid: _next(c, MessageType.STATE_UPDATE, MessageType.GAME_OVER)
            for pid, c in self.clients.items()
        }
        kinds = {m.type for m in replies.values()}
        assert len(kinds) == 1, f"clients got different message types: {kinds}"
        if kinds == {MessageType.GAME_OVER}:
            self.over = next(iter(replies.values())).payload
        else:
            self.states = {pid: m.payload for pid, m in replies.items()}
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
def seated(tmp_path: Path, players: int, seed: int, **changes: Any) -> Iterator[Table]:
    """A started Taki game; *changes* may replace the deck and the hand size."""
    assert set(changes) <= {"deck", "initial_hand_size"}
    data = GameConfig.from_json_file(CONFIG_PATH).to_dict()
    data.update(changes, shuffle_seed=seed)
    data["deck_size"] = len(data["deck"])
    path = tmp_path / "taki.json"
    path.write_text(json.dumps(data), encoding="utf-8")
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
            while len(_next(c, MessageType.LOBBY_UPDATE).payload["players"]) != players:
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


def _hand_ids(payload: dict[str, Any]) -> list[str]:
    return [c["card_id"] for c in payload["you"]["hand"]]


def _seat_after(seats: list[str], actor: str, steps: int) -> str:
    return seats[(seats.index(actor) + steps) % len(seats)]


def _play_and_check(table: Table) -> str | None:
    """One move, checked against the Taki rules; return what was verified."""
    actor, seats = table.holder, table.seats
    before = table.states[actor]
    direction = before["public_state"]["turn_direction"]
    _, action_type, data = table.move()
    if table.over is not None:
        assert table.over["reason"] == "empty_hand"
        assert table.over["winner_id"] == actor
        assert len(before["you"]["hand"]) == 1, "the winner must have played their last card"
        return None

    new_direction = table.public["public_state"]["turn_direction"]
    if action_type == "choose":
        assert table.public["pending_choice"] is None
        assert table.public["public_state"]["fields"]["active_color"] == data["value"]
        assert new_direction == direction
        assert table.holder == _seat_after(seats, actor, direction)
        return "choose"

    last = table.public["last_action"]
    assert last["player_id"] == actor and last["action_type"] == action_type
    if action_type != "play":
        assert new_direction == direction
        assert table.holder == _seat_after(seats, actor, direction)
        return action_type

    played = last["cards"][0]
    assert [played["card_id"]] == data["card_ids"]
    assert table.public["table"]["top_card"]["card_id"] == played["card_id"]
    value = played["attributes"]["value"]
    assert new_direction == (-direction if value == "reverse" else direction), (
        f"wrong turn direction after {value}"
    )
    if value == "change_color":
        choice = table.states[actor]["pending_choice"]
        assert choice is not None and choice["player_id"] == actor
        assert [o["value"] for o in choice["options"]] == ["red", "blue", "green", "yellow"]
        assert table.holder == actor, "the chooser keeps the turn until they choose"
        for pid, payload in table.states.items():
            assert payload["you"]["available_actions"] == []
            if pid != actor:
                assert payload["pending_choice"]["options"] == []
        return value
    assert table.public["pending_choice"] is None
    if value == "plus" or (value == "reverse" and len(seats) == 2):
        expected = actor
    else:
        expected = _seat_after(seats, actor, new_direction * (2 if value == "stop" else 1))
    assert table.holder == expected, f"wrong player after {value}"
    return value


@pytest.mark.parametrize("players", [2, 3, 4])
def test_full_game_from_deal_to_game_over(tmp_path: Path, players: int) -> None:
    with seated(tmp_path, players, seed=3) as table:
        assert all(len(s["you"]["hand"]) == 8 for s in table.states.values())
        assert table.public["zones"]["draw_pile"]["count"] == 92 - 8 * players - 1
        assert table.public["table"]["count"] == 1
        for _ in range(MAX_MOVES):
            _play_and_check(table)
            if table.over is not None:
                break
        assert table.over is not None, f"no winner after {MAX_MOVES} moves"


def test_stop_reverse_plus_and_change_color_over_tcp(tmp_path: Path) -> None:
    missing = {"stop", "reverse", "plus", "change_color", "choose"}
    for seed in SEEDS:
        with seated(tmp_path, 3, seed) as table:
            for _ in range(MAX_MOVES):
                missing.discard(_play_and_check(table))
                if table.over is not None or not missing:
                    break
        if not missing:
            return
    pytest.fail(f"never seen in {len(SEEDS)} games: {sorted(missing)}")


def _unmatched(copies: int) -> list[dict[str, str]]:
    """Four number cards that share no color and no value, *copies* of each."""
    pairs = [("red", "1"), ("blue", "3"), ("green", "4"), ("yellow", "5")]
    return [{"color": c, "value": v} for c, v in pairs for _ in range(copies)]


def test_empty_draw_pile_is_recycled_and_the_top_card_stays(tmp_path: Path) -> None:
    for seed in SEEDS:
        with seated(tmp_path, 3, seed, deck=_unmatched(4), initial_hand_size=2) as table:
            for _ in range(200):
                actor = table.holder
                public = table.public
                table_count = public["table"]["count"]
                top = public["table"]["top_card"]
                empty = public["public_state"]["draw_pile_count"] == 0
                held = len(table.states[actor]["you"]["hand"])
                _, action_type, _ = table.move()
                if table.over is not None:
                    break
                if action_type == "draw" and empty:
                    new = table.states[actor]
                    assert len(new["you"]["hand"]) == held + 1
                    assert new["table"]["count"] == 1
                    assert new["table"]["top_card"]["card_id"] == top["card_id"]
                    assert new["zones"]["draw_pile"]["count"] == table_count - 2
                    return
    pytest.fail(f"the draw pile was never recycled in {len(SEEDS)} games")


def test_players_pass_when_no_card_can_be_drawn_or_played(tmp_path: Path) -> None:
    # 3 hands of 1 card and 1 opening card: nothing matches and nothing is left.
    with seated(tmp_path, 3, 1, deck=_unmatched(1), initial_hand_size=1) as table:
        assert table.public["zones"]["draw_pile"]["count"] == 0
        for _ in range(4):
            actor, seats = table.holder, table.seats
            offered = table.states[actor]["you"]["available_actions"]
            assert [a["action_type"] for a in offered] == ["pass"]
            table.move()
            assert table.over is None
            assert table.holder == _seat_after(seats, actor, 1)
            assert table.public["last_action"]["action_type"] == "pass"
            assert table.public["table"]["count"] == 1
            assert [p["card_count"] for p in table.public["players"]] == [1, 1, 1]


@contextmanager
def open_choice(tmp_path: Path, players: int) -> Iterator[Table]:
    """A game played until some player has to choose."""
    for seed in SEEDS:
        with seated(tmp_path, players, seed) as table:
            for _ in range(MAX_MOVES):
                if table.over is not None or table.public["pending_choice"] is not None:
                    break
                table.move()
            if table.over is None and table.public["pending_choice"] is not None:
                yield table
                return
    pytest.fail(f"no choice was opened in {len(SEEDS)} games")


class TestChooserDisconnects:
    """The chooser drops out while the choice is open.

    Real TCP tests in which a player drops out already fail on the local
    development machine, so Windows CI judges this class.
    """

    def test_three_players_game_goes_on_to_a_winner(self, tmp_path: Path) -> None:
        with open_choice(tmp_path, 3) as table:
            chooser, seats = table.holder, table.seats
            direction = table.public["public_state"]["turn_direction"]
            old_seat = seats.index(chooser)
            table.clients.pop(chooser).close()
            table.receive()

            assert table.over is None
            left = [pid for pid in seats if pid != chooser]
            assert table.seats == left
            assert table.public["pending_choice"] is None
            assert table.public["public_state"]["fields"]["active_color"] is None
            assert table.holder == left[(old_seat if direction == 1 else old_seat - 1) % 2]
            mine = table.states[table.holder]
            play = next(
                a for a in mine["you"]["available_actions"] if a["action_type"] == "play"
            )
            assert sorted(play["playable_card_ids"]) == sorted(_hand_ids(mine)), (
                "after the chooser leaves, any card is legal"
            )

            for _ in range(MAX_MOVES):
                table.move()
                if table.over is not None:
                    break
            assert table.over is not None and table.over["reason"] == "empty_hand"

    def test_two_players_game_ends(self, tmp_path: Path) -> None:
        with open_choice(tmp_path, 2) as table:
            chooser = table.holder
            table.clients.pop(chooser).close()
            table.receive()
            (remaining,) = table.clients
            assert table.over is not None
            assert table.over["reason"] == "insufficient_players"
            assert table.over["winner_id"] == remaining

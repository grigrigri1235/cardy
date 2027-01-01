"""Whole-flow integration tests for the real engine adapter (issue #2).

Every test drives the production path end to end over real localhost TCP:

    host_game(config.json, engine_factory=make_engine)   -> server + router + lobby
    join_game(...)                                        -> more clients
    START_GAME -> ACTION ... -> GAME_OVER              -> through EngineAdapter

Each test runs twice (see the ``engine_functions`` fixture):

- ``reference``: ``cardy.engine.setup`` / ``rules`` are replaced by the
  test-only ``FakeEngineFunctions``. This always runs and proves the adapter,
  the networking layer and these tests work together.
- ``real``: the real ``setup`` / ``rules`` functions are used. While they are
  still Day-1 stubs (``NotImplementedError``) this variant is skipped; it
  starts running by itself as soon as the real functions are implemented.

Run only these tests with::

    python -m pytest tests/integration/test_engine_flow.py -v
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.engine import rules, setup
from cardy.engine.adapter import EngineAdapter, make_engine
from cardy.networking import CardyClient
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.start_screen import StartScreenResult, host_game, join_game
from tests.doubles.fake_engine import wire_card
from tests.doubles.fake_engine_functions import FakeEngineFunctions

SAMPLE_CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "sample.json"

_TIMEOUT = 5.0


def _skip_while_engine_is_stubbed() -> None:
    """Skip the calling test only if a real engine function is still a stub.

    Calls every real engine function once. Only ``NotImplementedError`` leads
    to a skip; any other error is a real bug and is allowed to fail the test.
    """
    config = GameConfig(deck_size=8, initial_hand_size=2, min_players=2, max_players=3)
    probe_players = [("probe-a", "A"), ("probe-b", "B"), ("probe-c", "C")]
    try:
        state = setup.start_game(setup.create_game(config), probe_players, random.Random(0))
        active_id = state.active_player_id
        active = next(p for p in state.players if p.player_id == active_id)
        rules.play_card(state, active.player_id, active.hand.cards[0].card_id)
        rules.next_turn(state)
        rules.check_end(state)
        rules.remove_player(state, active.player_id)
    except NotImplementedError as exc:
        pytest.skip(f"Real engine functions are still stubs: {exc}")


@pytest.fixture(params=["reference", "real"], autouse=True)
def engine_functions(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "reference":
        FakeEngineFunctions().install(monkeypatch)
    else:
        _skip_while_engine_is_stubbed()
    return str(request.param)


# --- session helpers -----------------------------------------------------------


class Session:
    """A hosted game plus every client connected to it, closed on teardown."""

    def __init__(self, host: StartScreenResult) -> None:
        self.host = host
        self.clients: list[CardyClient] = [host.client]

    @property
    def engine(self) -> EngineAdapter:
        assert self.host.router is not None
        engine = self.host.router.engine
        assert isinstance(engine, EngineAdapter)
        return engine

    def join(self, username: str) -> CardyClient:
        joined = join_game(self.host.host, self.host.port, username)
        self.clients.append(joined.client)
        return joined.client

    def rejoin_as_host(self, username: str) -> CardyClient:
        """Connect a new client that presents the session's host token."""
        assert self.host.server is not None
        client = CardyClient()
        self.clients.append(client)
        client.connect(
            self.host.host,
            self.host.port,
            username,
            host_token=self.host.server.config.host_token,
        )
        return client

    def close(self) -> None:
        for client in self.clients:
            client.close()
        if self.host.server is not None:
            self.host.server.stop()


HostFn = Callable[..., Session]


@pytest.fixture
def host_session(tmp_path: Path) -> Iterator[HostFn]:
    """Host a game through the real start-screen path with the real adapter."""
    sessions: list[Session] = []

    def _host(
        config: dict[str, Any] | Path,
        username: str = "Hana",
        shutdown_mode: ShutdownMode = ShutdownMode.KEEP_OPEN,
    ) -> Session:
        if isinstance(config, Path):
            config_path = config
        else:
            config_path = tmp_path / f"config-{len(sessions)}.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
        result = host_game(
            config_path,
            username,
            engine_factory=make_engine,
            shutdown_mode=shutdown_mode,
            socket_timeout=0.05,
        )
        session = Session(result)
        sessions.append(session)
        return session

    try:
        yield _host
    finally:
        for session in sessions:
            session.close()


def _config(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "game_name": "engine-flow",
        "deck_size": 12,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 4,
    }
    values.update(overrides)
    return values


def _next(client: CardyClient, *wanted: MessageType) -> WireMessage:
    """Return the next message of a *wanted* type; fail on any ERROR on the way."""
    deadline = time.monotonic() + _TIMEOUT
    while time.monotonic() < deadline:
        msg = client.receive(timeout=max(0.05, deadline - time.monotonic()))
        if msg is None:
            continue
        if msg.type in wanted:
            return msg
        if msg.type is MessageType.ERROR:
            raise AssertionError(f"Unexpected ERROR for {client.username!r}: {msg.payload}")
    names = "/".join(t.value for t in wanted)
    raise AssertionError(f"Timed out waiting for {names} on client {client.username!r}.")


def _next_error(client: CardyClient) -> dict[str, Any]:
    deadline = time.monotonic() + _TIMEOUT
    while time.monotonic() < deadline:
        msg = client.receive(timeout=max(0.05, deadline - time.monotonic()))
        if msg is not None and msg.type is MessageType.ERROR:
            return dict(msg.payload)
    raise AssertionError(f"Timed out waiting for ERROR on client {client.username!r}.")


def _wait_until(predicate: Callable[[], bool], timeout: float = _TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _wait_for_lobby_size(clients: list[CardyClient], size: int) -> None:
    for client in clients:
        while len(_next(client, MessageType.LOBBY_UPDATE).payload["players"]) != size:
            pass


def _start(starter: CardyClient, clients: list[CardyClient]) -> dict[CardyClient, dict[str, Any]]:
    starter.send_start_game()
    return {c: _next(c, MessageType.STATE_UPDATE).payload for c in clients}


def _hand_ids(state: dict[str, Any]) -> list[str]:
    return [card["card_id"] for card in state["you"]["hand"]]


def _client_for(clients: list[CardyClient], player_id: str | None) -> CardyClient:
    for client in clients:
        if client.player_id == player_id:
            return client
    raise AssertionError(f"No client has player_id {player_id!r}.")


def _play_first_card(
    clients: list[CardyClient], states: dict[CardyClient, dict[str, Any]]
) -> tuple[CardyClient, str, dict[CardyClient, WireMessage]]:
    """Let the active player play the first card of their hand; collect replies."""
    active_id = next(iter(states.values()))["active_player_id"]
    actor = _client_for(clients, active_id)
    card_id = _hand_ids(states[actor])[0]
    actor.send_action("play", {"card_ids": [card_id]})
    replies = {
        c: _next(c, MessageType.STATE_UPDATE, MessageType.GAME_OVER) for c in clients
    }
    return actor, card_id, replies


def _play_to_game_over(
    clients: list[CardyClient], states: dict[CardyClient, dict[str, Any]]
) -> dict[CardyClient, dict[str, Any]]:
    for _ in range(200):
        _actor, _card, replies = _play_first_card(clients, states)
        types = {msg.type for msg in replies.values()}
        assert len(types) == 1, f"Clients disagree on message type: {types}"
        if types == {MessageType.GAME_OVER}:
            raise AssertionError("GAME_OVER came without a last STATE_UPDATE.")
        if {msg.payload["phase"] for msg in replies.values()} == {"FINISHED"}:
            # The last state comes first, then the result.
            over = {c: c.receive(timeout=5.0) for c in clients}
            assert {m.type for m in over.values()} == {MessageType.GAME_OVER}
            return {c: msg.payload for c, msg in over.items()}
        states = {c: msg.payload for c, msg in replies.items()}
    raise AssertionError("Game did not reach GAME_OVER.")


# --- tests -----------------------------------------------------------------------


def test_host_join_start_play_to_win_with_sample_config(host_session: HostFn) -> None:
    session = host_session(SAMPLE_CONFIG_PATH)
    hana = session.host.client
    omar = session.join("Omar")
    clients = [hana, omar]
    _wait_for_lobby_size(clients, 2)
    assert hana.is_host and not omar.is_host
    assert session.engine.get_state().phase is GamePhase.LOBBY

    states = _start(hana, clients)

    # Dealing: 5 cards each from one 52-card deck, hidden from the other player.
    hana_hand, omar_hand = _hand_ids(states[hana]), _hand_ids(states[omar])
    assert len(hana_hand) == len(omar_hand) == 5
    assert len(set(hana_hand + omar_hand)) == 10
    assert all(not card_id.isdigit() for card_id in hana_hand + omar_hand)
    for client, state in states.items():
        assert state["phase"] == "PLAYING"
        assert state["you"]["player_id"] == client.player_id
        assert state["active_player_id"] == hana.player_id
        assert state["winner_id"] is None
        assert state["table"] == {"cards": [], "top_card": None, "count": 0}
        assert [p["card_count"] for p in state["players"]] == [5, 5]
        assert [p["player_id"] for p in state["players"]] == [hana.player_id, omar.player_id]
    assert not set(omar_hand) & set(json.dumps(states[hana]).split('"'))
    assert "deck" not in json.dumps(states[hana])
    assert "shuffle_seed" not in json.dumps(states[hana])

    # First move: the card goes to the table and the turn passes on.
    actor, card_id, replies = _play_first_card(clients, states)
    assert actor is hana
    states = {c: msg.payload for c, msg in replies.items()}
    for state in states.values():
        assert state["table"]["top_card"] == wire_card(card_id)
        assert state["table"]["count"] == 1
        assert state["active_player_id"] == omar.player_id
        assert [p["card_count"] for p in state["players"]] == [4, 5]
    assert card_id not in _hand_ids(states[hana])

    # Play on: the host moves first, so the host empties their hand first.
    game_over = _play_to_game_over(clients, states)
    assert game_over[hana] == game_over[omar]
    assert game_over[hana] == {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": hana.player_id,
        "winner_username": "Hana",
    }

    final = session.engine.get_state()
    assert final.phase is GamePhase.FINISHED
    assert final.winner_id == hana.player_id
    assert final.active_player_id is None
    assert len(final.table.cards) == 9
    assert [len(p.hand) for p in final.players] == [0, 1]


def test_rejected_moves_return_errors_and_do_not_change_the_game(
    host_session: HostFn,
) -> None:
    session = host_session(_config())
    hana = session.host.client
    omar = session.join("Omar")
    clients = [hana, omar]
    _wait_for_lobby_size(clients, 2)
    states = _start(hana, clients)
    before = session.engine.get_state()

    omar.send_action("play", {"card_ids": [_hand_ids(states[omar])[0]]})
    out_of_turn = _next_error(omar)
    assert out_of_turn["code"] == "OUT_OF_TURN"

    hana.send_action("play", {"card_ids": [_hand_ids(states[omar])[0]]})
    not_your_card = _next_error(hana)
    assert not_your_card["code"] == "INVALID_CARD"

    assert session.engine.get_state() is before

    # The game still works after the rejected moves.
    actor, card_id, replies = _play_first_card(clients, states)
    assert actor is hana
    assert replies[omar].payload["table"]["top_card"] == wire_card(card_id)
    assert replies[omar].payload["active_player_id"] == omar.player_id


def test_clean_leave_passes_turn_then_last_player_wins_by_forfeit(
    host_session: HostFn,
) -> None:
    session = host_session(_config(min_players=3))
    hana = session.host.client
    omar = session.join("Omar")
    lior = session.join("Lior")
    clients = [hana, omar, lior]
    _wait_for_lobby_size(clients, 3)
    states = _start(hana, clients)
    assert states[omar]["active_player_id"] == hana.player_id
    hana_id, omar_id, lior_id = hana.player_id, omar.player_id, lior.player_id

    # The active player leaves cleanly (close() sends LEAVE first).
    hana.close()

    after_leave = {c: _next(c, MessageType.STATE_UPDATE).payload for c in (omar, lior)}
    for state in after_leave.values():
        assert state["phase"] == "PLAYING"
        assert [p["player_id"] for p in state["players"]] == [omar_id, lior_id]
        assert state["active_player_id"] == omar_id
        assert [p["card_count"] for p in state["players"]] == [2, 2]
    assert _hand_ids(after_leave[omar]) == _hand_ids(states[omar])
    assert hana_id not in [p.player_id for p in session.engine.get_state().players]

    # The game goes on between the two who stayed.
    actor, card_id, replies = _play_first_card([omar, lior], after_leave)
    assert actor is omar
    assert replies[lior].payload["table"]["top_card"] == wire_card(card_id)
    assert replies[lior].payload["active_player_id"] == lior_id

    # A second clean leave drops the game below two players: forfeit win.
    omar.close()

    game_over = _next(lior, MessageType.GAME_OVER).payload
    assert game_over == {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": lior_id,
        "winner_username": "Lior",
    }
    final = session.engine.get_state()
    assert final.phase is GamePhase.FINISHED
    assert final.winner_id == lior_id
    assert [p.player_id for p in final.players] == [lior_id]


def test_reset_mode_starts_a_fresh_round_on_the_same_engine_with_new_ids(
    host_session: HostFn,
) -> None:
    session = host_session(
        _config(initial_hand_size=1, shuffle_seed=2024),
        shutdown_mode=ShutdownMode.RESET,
    )
    lobby = session.host.lobby
    server = session.host.server
    assert lobby is not None and server is not None
    engine = session.engine

    # Round 1.
    hana = session.host.client
    omar = session.join("Omar")
    round_one = [hana, omar]
    _wait_for_lobby_size(round_one, 2)
    round_one_ids = [hana.player_id, omar.player_id]
    states = _start(hana, round_one)
    round_one_first_hand = _hand_ids(states[hana])

    game_over = _play_to_game_over(round_one, states)
    assert game_over[omar]["reason"] == "empty_hand"
    assert game_over[omar]["winner_id"] == hana.player_id

    # RESET: the server stays up, drops the clients and empties the lobby.
    assert _wait_until(lambda: lobby.phase is GamePhase.LOBBY and lobby.player_count == 0)
    assert server.is_running is True
    assert session.engine is engine
    for client in round_one:
        client.close()

    # Round 2: the host reconnects and a new player joins. New connections
    # get new player ids, because the lobby keeps counting across rounds.
    dana = session.rejoin_as_host("Dana")
    eli = session.join("Eli")
    round_two = [dana, eli]
    _wait_for_lobby_size(round_two, 2)
    assert dana.is_host and not eli.is_host
    round_two_ids = [dana.player_id, eli.player_id]
    assert not set(round_two_ids) & set(round_one_ids)
    assert round_two_ids == ["player-3", "player-4"]

    states = _start(dana, round_two)

    for client, state in states.items():
        assert state["phase"] == "PLAYING"
        assert state["you"]["player_id"] == client.player_id
        assert [p["player_id"] for p in state["players"]] == round_two_ids
        assert [p["card_count"] for p in state["players"]] == [1, 1]
        assert state["active_player_id"] == round_two_ids[0]
        assert state["winner_id"] is None
        assert state["table"] == {"cards": [], "top_card": None, "count": 0}
    # Same shuffle_seed: every round deals the same cards to the same seats.
    assert _hand_ids(states[dana]) == round_one_first_hand

    game_over = _play_to_game_over(round_two, states)
    assert game_over[dana] == game_over[eli]
    assert game_over[dana]["reason"] == "empty_hand"
    assert game_over[dana]["winner_id"] == round_two_ids[0]
    assert game_over[dana]["winner_username"] == "Dana"
    assert session.engine is engine

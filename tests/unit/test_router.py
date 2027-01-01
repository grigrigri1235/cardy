"""Unit tests for GameSessionRouter (Issue #20)."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    EngineResult,
    GameAction,
    GamePhase,
    GameStateProtocol,
)
from cardy.networking.client import CardyClient, ClientError
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer, ClientConnection
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, make_message
from tests.doubles.fake_engine import FakeGameEngine


@contextmanager
def raw_tcp_client(
    host: str, port: int, timeout: float = 3.0
) -> Iterator[tuple[socket.socket, FrameReader]]:
    """Open a real loopback TCP socket + FrameReader for testing unjoined/raw commands."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect((host, port))
    reader = FrameReader()
    try:
        yield sock, reader
    finally:
        try:
            sock.close()
        except OSError:
            pass


def wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    """Poll *predicate* until truthy or *timeout* expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _recv_until_type(
    client: CardyClient, msg_type: MessageType, timeout: float = 3.0
) -> dict[str, Any]:
    """Receive messages from *client* until *msg_type* arrives, returning its payload."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        msg = client.receive(timeout=remaining)
        if msg is None:
            continue
        if msg.type is msg_type:
            return msg.payload
    raise AssertionError(f"Timed out waiting for {msg_type.value} on client {client.player_id}")


def _make_session(
    *,
    config: GameConfig | None = None,
    hands: dict[str, list[str]] | None = None,
    cards_per_player: int = 3,
    host_token: str | None = None,
    state_notifier: Any = None,
    error_notifier: Any = None,
    game_over_notifier: Any = None,
    disconnect_handler: Any = None,
) -> tuple[CardyServer, FakeGameEngine, LobbyManager, GameSessionRouter]:
    cfg = config or GameConfig(
        deck_size=52,
        initial_hand_size=cards_per_player,
        min_players=2,
        max_players=4,
        game_name="router-test",
    )
    server = CardyServer(socket_timeout=0.05, host_token=host_token)
    engine = FakeGameEngine(config=cfg, hands=hands, cards_per_player=cards_per_player)
    lobby = LobbyManager(cfg, host_token=host_token)
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        state_notifier=state_notifier,
        error_notifier=error_notifier,
        game_over_notifier=game_over_notifier,
        disconnect_handler=disconnect_handler,
    )
    return server, engine, lobby, router


# ---------------------------------------------------------------------------
# JOIN -> WELCOME + LOBBY_UPDATE & Registration Errors
# ---------------------------------------------------------------------------


def test_join_sends_welcome_and_broadcasts_lobby_update() -> None:
    server, _engine, lobby, _router = _make_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            w1 = c1.connect(server.host, server.port, " Alice ")
            assert w1.type is MessageType.WELCOME
            assert w1.payload == {
                "player_id": "player-1",
                "username": "Alice",
                "is_host": True,
            }

            lobby1 = _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            assert lobby1 == {
                "phase": "LOBBY",
                "host_id": "player-1",
                "players": [{"player_id": "player-1", "username": "Alice", "is_host": True}],
                "min_players": 2,
                "max_players": 4,
                "game_name": "router-test",
            }

            w2 = c2.connect(server.host, server.port, "Bob")
            assert w2.type is MessageType.WELCOME
            assert w2.payload == {
                "player_id": "player-2",
                "username": "Bob",
                "is_host": False,
            }

            lobby_c1 = _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            lobby_c2 = _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            expected_lobby = {
                "phase": "LOBBY",
                "host_id": "player-1",
                "players": [
                    {"player_id": "player-1", "username": "Alice", "is_host": True},
                    {"player_id": "player-2", "username": "Bob", "is_host": False},
                ],
                "min_players": 2,
                "max_players": 4,
                "game_name": "router-test",
            }
            assert lobby_c1 == expected_lobby
            assert lobby_c2 == expected_lobby
            assert lobby.player_count == 2


def test_join_rejections_return_clean_error_responses() -> None:
    server, _engine, _lobby, _router = _make_session(host_token="secret-token")
    with server:
        with CardyClient() as c_host:
            w_host = c_host.connect(server.host, server.port, "Host", host_token="secret-token")
            assert w_host.payload["is_host"] is True
            _recv_until_type(c_host, MessageType.LOBBY_UPDATE)

            # Duplicate username rejected
            with CardyClient() as c_dup:
                with pytest.raises(ClientError) as exc_info:
                    c_dup.connect(server.host, server.port, "Host")
                assert exc_info.value.code == "DUPLICATE_USERNAME"

            # Invalid host_token rejected
            with CardyClient() as c_bad_tok:
                with pytest.raises(ClientError) as exc_info:
                    c_bad_tok.connect(server.host, server.port, "Mallory", host_token="wrong")
                assert exc_info.value.code == "INVALID_HOST_TOKEN"

            # Empty username rejected via raw socket
            with raw_tcp_client(server.host, server.port) as (sock, reader):
                send_message(sock, make_message(MessageType.JOIN, {"username": "   "}))
                err = reader.recv_message(sock)
                assert err is not None
                assert err["type"] == "ERROR"
                assert err["payload"]["code"] == "INVALID_USERNAME"

            # Second JOIN on already-joined client returns ALREADY_JOINED
            c_host.send(MessageType.JOIN, {"username": "Host2"})
            err_payload = _recv_until_type(c_host, MessageType.ERROR)
            assert err_payload["code"] == "ALREADY_JOINED"


# ---------------------------------------------------------------------------
# Pre-JOIN & Pre-START_GAME Guards
# ---------------------------------------------------------------------------


def test_commands_before_join_are_rejected_with_handshake_required() -> None:
    server, _engine, _lobby, _router = _make_session()
    with server:
        with raw_tcp_client(server.host, server.port) as (sock, reader):
            send_message(sock, make_message(MessageType.START_GAME, {}))
            err1 = reader.recv_message(sock)
            assert err1 is not None and err1["type"] == "ERROR"
            assert err1["payload"]["code"] == "HANDSHAKE_REQUIRED"

            send_message(
                sock,
                make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_ids": ["c-0-0"]}}),
            )
            err2 = reader.recv_message(sock)
            assert err2 is not None and err2["type"] == "ERROR"
            assert err2["payload"]["code"] == "HANDSHAKE_REQUIRED"


def test_play_before_start_game_is_rejected() -> None:
    server, engine, lobby, _router = _make_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_action("play", {"card_ids": ["c-0-0"]})
            err = _recv_until_type(c1, MessageType.ERROR)
            assert err["code"] == "INVALID_ACTION"
            assert lobby.phase is GamePhase.LOBBY
            assert engine.get_state().phase is GamePhase.LOBBY


# ---------------------------------------------------------------------------
# START_GAME Authorization & Engine Invocation
# ---------------------------------------------------------------------------


def test_non_host_start_game_rejected_and_min_players_enforced() -> None:
    server, engine, lobby, _router = _make_session()
    with server:
        with CardyClient() as c1:
            c1.connect(server.host, server.port, "Alice")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)

            # Host cannot start with fewer than min_players (2)
            c1.send_start_game()
            err_min = _recv_until_type(c1, MessageType.ERROR)
            assert err_min["code"] == "NOT_ENOUGH_PLAYERS"
            assert lobby.phase is GamePhase.LOBBY

            with CardyClient() as c2:
                c2.connect(server.host, server.port, "Bob")
                _recv_until_type(c1, MessageType.LOBBY_UPDATE)
                _recv_until_type(c2, MessageType.LOBBY_UPDATE)

                # Non-host Bob cannot start the game
                c2.send_start_game()
                err_non_host = _recv_until_type(c2, MessageType.ERROR)
                assert err_non_host["code"] == "NOT_HOST"
                assert lobby.phase is GamePhase.LOBBY
                assert engine.get_state().phase is GamePhase.LOBBY


def test_host_start_game_invokes_engine_and_notifies_state() -> None:
    notified_states: list[GameStateProtocol] = []
    server, engine, lobby, _router = _make_session(
        state_notifier=lambda state: notified_states.append(state),
    )
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            assert wait_until(lambda: len(notified_states) == 1)

            assert lobby.phase is GamePhase.PLAYING
            state = engine.get_state()
            assert state.phase is GamePhase.PLAYING
            assert [(p.player_id, p.username) for p in state.players] == [
                ("player-1", "Alice"),
                ("player-2", "Bob"),
            ]
            assert notified_states[0].active_player_id == "player-1"

            # Starting again after game started fails cleanly
            c1.send_start_game()
            err_started = _recv_until_type(c1, MessageType.ERROR)
            assert err_started["code"] == "GAME_ALREADY_STARTED"

            # New client trying to JOIN after START_GAME is rejected
            with CardyClient() as c3:
                with pytest.raises(ClientError) as exc_info:
                    c3.connect(server.host, server.port, "Charlie")
                assert exc_info.value.code == "GAME_ALREADY_STARTED"


def test_default_state_notifier_fallback_broadcasts_state_update() -> None:
    server, _engine, _lobby, _router = _make_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            s1 = _recv_until_type(c1, MessageType.STATE_UPDATE)
            s2 = _recv_until_type(c2, MessageType.STATE_UPDATE)
            assert s1["phase"] == "PLAYING"
            assert s1["active_player_id"] == "player-1"
            assert s2["phase"] == "PLAYING"
            assert s2["active_player_id"] == "player-1"
            assert s1["you"]["player_id"] == "player-1"
            assert s2["you"]["player_id"] == "player-2"
            assert s1["players"] == s2["players"]
            assert s1["table"] == s2["table"]


# ---------------------------------------------------------------------------
# Play Routing, Engine Errors, Security & GAME_OVER
# ---------------------------------------------------------------------------


def test_play_routes_to_engine_and_handles_out_of_turn_and_invalid_card() -> None:
    server, engine, _lobby, _router = _make_session(
        hands={"player-1": ["a1", "a2"], "player-2": ["b1", "b2"]},
    )
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            # Out-of-turn play by Bob -> OUT_OF_TURN
            c2.send_action("play", {"card_ids": ["b1"]})
            err_turn = _recv_until_type(c2, MessageType.ERROR)
            assert err_turn["code"] == "OUT_OF_TURN"

            # Spoofed player_id in payload from Bob -> still bound to Bob (player-2) -> OUT_OF_TURN
            c2.send(
                MessageType.ACTION,
                {
                    "action_type": "play",
                    "player_id": "player-1",
                    "payload": {"card_ids": ["a1"], "player_id": "player-1"},
                },
            )
            err_spoof = _recv_until_type(c2, MessageType.ERROR)
            assert err_spoof["code"] == "OUT_OF_TURN"

            # Missing card ids in payload -> INVALID_ACTION
            c1.send_action("play", {})
            err_missing = _recv_until_type(c1, MessageType.ERROR)
            assert err_missing["code"] == "INVALID_ACTION"

            # Active player plays card not in hand -> INVALID_CARD
            c1.send_action("play", {"card_ids": ["not-in-hand"]})
            err_card = _recv_until_type(c1, MessageType.ERROR)
            assert err_card["code"] == "INVALID_CARD"

            # Valid play by Alice -> table updated, turn advances to Bob
            c1.send_action("play", {"card_ids": ["a1"]})
            st1 = _recv_until_type(c1, MessageType.STATE_UPDATE)
            st2 = _recv_until_type(c2, MessageType.STATE_UPDATE)
            assert st1["active_player_id"] == "player-2"
            assert st2["active_player_id"] == "player-2"

            state = engine.get_state()
            assert state.table.top_card is not None
            assert state.table.top_card.card_id == "a1"
            assert state.active_player_id == "player-2"


def test_winning_play_triggers_game_over_and_rejects_further_plays() -> None:
    game_over_results: list[EngineResult] = []
    server, engine, lobby, router = _make_session(
        hands={"player-1": ["last-card"], "player-2": ["b1", "b2"]},
    )
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            # Play winning card using default fallback GAME_OVER broadcaster
            c1.send_action("play", {"card_ids": ["last-card"]})
            go1 = _recv_until_type(c1, MessageType.GAME_OVER)
            go2 = _recv_until_type(c2, MessageType.GAME_OVER)
            expected_go = {
                "phase": "FINISHED",
                "reason": "empty_hand",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert go1 == expected_go
            assert go2 == expected_go
            assert lobby.phase is GamePhase.FINISHED
            assert engine.get_state().phase is GamePhase.FINISHED

            # Further play after FINISHED is rejected
            c2.send_action("play", {"card_ids": ["b1"]})
            err_finished = _recv_until_type(c2, MessageType.ERROR)
            assert err_finished["code"] == "INVALID_ACTION"

    # Also verify custom game_over_notifier hook is invoked on win
    server2, _engine2, _lobby2, _router2 = _make_session(
        hands={"player-1": ["only-card"], "player-2": ["b1"]},
        game_over_notifier=lambda res: game_over_results.append(res),
    )
    with server2:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server2.host, server2.port, "Alice")
            c2.connect(server2.host, server2.port, "Bob")
            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            c1.send_action("play", {"card_ids": ["only-card"]})
            assert wait_until(lambda: len(game_over_results) == 1)
            assert game_over_results[0].game_over is True
            assert game_over_results[0].winner_id == "player-1"


# ---------------------------------------------------------------------------
# LEAVE / Disconnect Coordination & Custom Hooks
# ---------------------------------------------------------------------------


def test_lobby_leave_removes_player_reassigns_host_and_broadcasts_lobby_update() -> None:
    server, engine, lobby, _router = _make_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)  # Bob join

            # Host Alice leaves while in LOBBY
            c1.close()

            lobby_after = _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            assert lobby_after == {
                "phase": "LOBBY",
                "host_id": "player-2",
                "players": [{"player_id": "player-2", "username": "Bob", "is_host": True}],
                "min_players": 2,
                "max_players": 4,
                "game_name": "router-test",
            }
            assert lobby.host_id == "player-2"
            c2_conn = server.get_connection_by_player("player-2")
            assert c2_conn is not None and c2_conn.is_host is True

            # New player joins and promoted host Bob can START_GAME
            with CardyClient() as c3:
                c3.connect(server.host, server.port, "Charlie")
                _recv_until_type(c2, MessageType.LOBBY_UPDATE)
                _recv_until_type(c3, MessageType.LOBBY_UPDATE)

                c2.send_start_game()
                st2 = _recv_until_type(c2, MessageType.STATE_UPDATE)
                assert st2["phase"] == "PLAYING"
                assert st2["active_player_id"] == "player-2"
                assert engine.get_state().phase is GamePhase.PLAYING


def test_playing_disconnect_invokes_disconnect_handler_hook() -> None:
    disconnected_players: list[str] = []
    server, _engine, _lobby, _router = _make_session(
        disconnect_handler=lambda conn: disconnected_players.append(conn.player_id or ""),
    )
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)

            c2.close()
            assert wait_until(lambda: disconnected_players == ["player-2"])


def test_playing_unjoined_probe_disconnect_does_not_invoke_disconnect_handler() -> None:
    disconnected_conns: list[str] = []
    server, _engine, _lobby, _router = _make_session(
        disconnect_handler=lambda conn: disconnected_conns.append(conn.conn_id),
    )
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)

            # Unjoined TCP probe connects and disconnects without completing JOIN
            with raw_tcp_client(server.host, server.port) as (probe_sock, _reader):
                assert wait_until(lambda: server.connection_count == 3)
                send_message(probe_sock, make_message(MessageType.START_GAME, {}))
            assert wait_until(lambda: server.connection_count == 2)
            assert disconnected_conns == []

            # Now joined player disconnects -> disconnect_handler IS invoked
            c2.close()
            assert wait_until(lambda: len(disconnected_conns) == 1)


def test_custom_error_notifier_and_attach_detach() -> None:
    captured_errors: list[tuple[str | None, str, str]] = []
    cfg = GameConfig(deck_size=52, initial_hand_size=3, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    engine = FakeGameEngine(config=cfg)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        error_notifier=lambda conn, code, msg: captured_errors.append((conn.player_id, code, msg)),
        auto_attach=False,
    )
    assert router.is_attached is False
    router.attach()
    assert router.is_attached is True

    with server:
        with CardyClient() as c1:
            c1.connect(server.host, server.port, "Alice")
            c1.send_start_game()
            assert wait_until(lambda: len(captured_errors) == 1)
            assert captured_errors[0][0] == "player-1"
            assert captured_errors[0][1] == "NOT_ENOUGH_PLAYERS"

    router.detach()
    assert router.is_attached is False


def test_concurrent_joins_preserve_atomic_single_host_and_order() -> None:
    server, _engine, lobby, _router = _make_session()
    with server:
        num_clients = 4
        start_barrier = threading.Barrier(num_clients)
        done_barrier = threading.Barrier(num_clients)
        welcomes: list[dict[str, Any]] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            try:
                with CardyClient() as client:
                    start_barrier.wait(timeout=3.0)
                    welcome = client.connect(server.host, server.port, f"Player-{idx}")
                    with lock:
                        welcomes.append(welcome.payload)
                    done_barrier.wait(timeout=3.0)
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        assert not errors
        assert len(welcomes) == num_clients
        assert sum(1 for w in welcomes if w["is_host"]) == 1
        assert len({w["player_id"] for w in welcomes}) == num_clients
        assert wait_until(lambda: lobby.player_count == 0)


# ---------------------------------------------------------------------------
# ACTION routing (#87)
# ---------------------------------------------------------------------------


class _RecordingEngine(FakeGameEngine):
    """Fake engine that records every action and returns the unchanged state."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.actions: list[Any] = []

    def handle_action(self, action: Any) -> EngineResult:
        self.actions.append(action)
        return EngineResult(state=self.get_state())


def _make_recording_session() -> tuple[CardyServer, _RecordingEngine, LobbyManager, GameSessionRouter]:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=3,
        min_players=2,
        max_players=4,
        game_name="router-action-test",
    )
    server = CardyServer(socket_timeout=0.05)
    engine = _RecordingEngine(config=cfg, cards_per_player=3)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, engine, lobby)
    return server, engine, lobby, router


def _start_two_player_game(
    server: CardyServer, c1: CardyClient, c2: CardyClient
) -> None:
    c1.connect(server.host, server.port, "Alice")
    c2.connect(server.host, server.port, "Bob")
    _recv_until_type(c1, MessageType.LOBBY_UPDATE)
    _recv_until_type(c2, MessageType.LOBBY_UPDATE)
    c1.send_start_game()
    _recv_until_type(c1, MessageType.STATE_UPDATE)
    _recv_until_type(c2, MessageType.STATE_UPDATE)


def test_action_before_join_is_rejected_with_handshake_required() -> None:
    server, engine, _lobby, _router = _make_recording_session()
    with server:
        with raw_tcp_client(server.host, server.port) as (sock, reader):
            send_message(
                sock,
                make_message(MessageType.ACTION, {"action_type": "pass", "payload": {}}),
            )
            err = reader.recv_message(sock)
            assert err is not None and err["type"] == "ERROR"
            assert err["payload"]["code"] == "HANDSHAKE_REQUIRED"
    assert engine.actions == []


def test_action_play_and_pass_reach_engine_as_game_action_with_bound_player_id() -> None:
    server, engine, _lobby, _router = _make_recording_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            _start_two_player_game(server, c1, c2)

            c1.send_action("play", {"card_ids": ["a1", "a2"]})
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            c2.send_action("pass")
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            # Spoofed player_ids (outer and inner) are ignored.
            c2.send(
                MessageType.ACTION,
                {
                    "action_type": "play",
                    "player_id": "player-1",
                    "payload": {"card_ids": ["b1"], "player_id": "player-1"},
                },
            )
            _recv_until_type(c2, MessageType.STATE_UPDATE)

    assert len(engine.actions) == 3
    assert all(isinstance(a, GameAction) for a in engine.actions)
    play, pass_, spoof = engine.actions
    assert (play.player_id, play.action_type) == ("player-1", "play")
    assert dict(play.payload) == {"card_ids": ("a1", "a2")}
    assert (pass_.player_id, pass_.action_type) == ("player-2", "pass")
    assert dict(pass_.payload) == {}
    assert spoof.player_id == "player-2"
    assert dict(spoof.payload) == {"card_ids": ("b1",), "player_id": "player-1"}


def test_action_unknown_type_and_payload_are_forwarded_whole() -> None:
    server, engine, _lobby, _router = _make_recording_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            _start_two_player_game(server, c1, c2)
            c1.send_action("foo", {"x": [1, {"y": 2}]})
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            c2.send(MessageType.ACTION, {"action_type": "bar", "payload": None})
            _recv_until_type(c2, MessageType.STATE_UPDATE)

    foo, bar = engine.actions
    assert (foo.player_id, foo.action_type) == ("player-1", "foo")
    assert foo.payload == {"x": (1, {"y": 2})}
    assert (bar.action_type, dict(bar.payload)) == ("bar", {})


def test_action_bad_payloads_get_unicast_invalid_action_error() -> None:
    server, engine, _lobby, _router = _make_recording_session()
    bad_payloads: list[dict[str, Any]] = [
        {},
        {"action_type": "", "payload": {}},
        {"action_type": "  ", "payload": {}},
        {"action_type": 7, "payload": {}},
        {"action_type": ["play"], "payload": {}},
        {"action_type": "play", "payload": "a1"},
        {"action_type": "play", "payload": ["a1"]},
        {"action_type": "play", "payload": []},
    ]
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            _start_two_player_game(server, c1, c2)
            for bad in bad_payloads:
                c1.send(MessageType.ACTION, bad)
                err = _recv_until_type(c1, MessageType.ERROR)
                assert err["code"] == "INVALID_ACTION", bad
            # Errors are unicast: the other client got nothing.
            assert c2.receive(timeout=0.1) is None
    assert engine.actions == []


@pytest.mark.parametrize("error", [TypeError, ValueError, KeyError, RecursionError])
def test_engine_crash_on_odd_payload_gets_invalid_action_and_keeps_connection(
    error: type[Exception],
) -> None:
    server, engine, _lobby, _router = _make_recording_session()

    def explode(_action: Any) -> Any:
        raise error("secret detail")

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            _start_two_player_game(server, c1, c2)
            engine.handle_action = explode  # type: ignore[method-assign]
            for _ in range(2):
                c1.send_action("foo", {})
                err = _recv_until_type(c1, MessageType.ERROR)
                assert err["code"] == "INVALID_ACTION"
                assert "secret" not in err["message"]
            assert c2.receive(timeout=0.1) is None


def test_action_payload_nested_too_deep_to_freeze_gets_invalid_action() -> None:
    server, engine, _lobby, _router = _make_recording_session()
    deep: list[Any] = []
    for _ in range(700):
        deep = [deep]
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            _start_two_player_game(server, c1, c2)
            c1.send_action("foo", {"x": deep})
            assert _recv_until_type(c1, MessageType.ERROR)["code"] == "INVALID_ACTION"
    assert engine.actions == []


def test_action_outside_playing_phase_is_rejected_then_routes() -> None:
    server, engine, _lobby, _router = _make_recording_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_action("pass")
            err = _recv_until_type(c1, MessageType.ERROR)
            assert err["code"] == "INVALID_ACTION"
            assert engine.actions == []

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            c1.send_action("play", {"card_ids": ["a1"]})
            _recv_until_type(c1, MessageType.STATE_UPDATE)

    assert len(engine.actions) == 1
    routed = engine.actions[0]
    assert isinstance(routed, GameAction)
    assert (routed.player_id, routed.action_type) == ("player-1", "play")
    assert dict(routed.payload) == {"card_ids": ("a1",)}


def test_action_handler_is_registered_on_attach_and_removed_on_detach() -> None:
    server, _engine, _lobby, router = _make_recording_session()
    assert MessageType.ACTION in server._handlers
    router.detach()
    assert MessageType.ACTION not in server._handlers
    router.attach()
    assert MessageType.ACTION in server._handlers

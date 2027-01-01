"""Unit tests for StateBroadcaster (Issue #23)."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GamePhase
from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.client import CardyClient
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer, ClientConnection
from cardy.protocol.framing import FrameReader
from cardy.protocol.messages import MessageType, WireMessage
from tests.doubles.fake_engine import (
    FakeCard,
    FakeGameEngine,
    FakeGameState,
    FakeHand,
    FakePlayer,
    FakeTable,
    wire_card,
)


@contextmanager
def raw_tcp_client(
    host: str, port: int, timeout: float = 2.0
) -> Iterator[tuple[socket.socket, FrameReader]]:
    """Open a raw unjoined loopback TCP connection."""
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
) -> WireMessage:
    """Wait for the next wire message of *msg_type* on *client*."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        msg = client.receive(timeout=remaining)
        if msg is None:
            continue
        if msg.type is msg_type:
            return msg
    raise AssertionError(
        f"Timed out waiting for {msg_type.value} on client {client.player_id}"
    )


def _assert_no_message_of_type(
    client: CardyClient, msg_type: MessageType, wait_seconds: float = 0.15
) -> None:
    """Assert that *client* does not receive *msg_type* within *wait_seconds*."""
    time.sleep(wait_seconds)
    for msg in client.poll_messages():
        assert msg.type is not msg_type, (
            f"Unexpected {msg_type.value} received by {client.player_id}: {msg.payload}"
        )


def _make_session(
    *,
    hands: dict[str, list[str]] | None = None,
    cards_per_player: int = 3,
    min_players: int = 2,
    max_players: int = 4,
    error_responder: Any = None,
    auto_attach: bool = True,
) -> tuple[CardyServer, FakeGameEngine, LobbyManager, GameSessionRouter, StateBroadcaster]:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=cards_per_player,
        min_players=min_players,
        max_players=max_players,
        game_name="broadcaster-test",
    )
    server = CardyServer(socket_timeout=0.05)
    engine = FakeGameEngine(config=cfg, hands=hands, cards_per_player=cards_per_player)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, engine, lobby)
    broadcaster = StateBroadcaster(server, lobby, error_responder=error_responder)
    if auto_attach:
        broadcaster.attach_to_router(router)
    return server, engine, lobby, router, broadcaster


class _BrokenSocket:
    """Minimal socket stand-in that raises OSError on sendall."""

    def __init__(self, exc: OSError | None = None) -> None:
        self._exc = exc or BrokenPipeError("simulated broken pipe")

    def recv(self, _bufsize: int) -> bytes:
        raise TimeoutError("simulated idle read")

    def sendall(self, _data: bytes) -> None:
        raise self._exc

    def shutdown(self, _how: int) -> None:
        pass

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Constructor & Attachment Validation
# ---------------------------------------------------------------------------


def test_constructor_and_attach_validation() -> None:
    cfg = GameConfig(deck_size=52, initial_hand_size=3, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    engine = FakeGameEngine(config=cfg)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, engine, lobby)

    with pytest.raises(ValueError, match="server"):
        StateBroadcaster(None, lobby)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="lobby"):
        StateBroadcaster(server, None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="error_responder"):
        StateBroadcaster(server, lobby, error_responder="not-callable")  # type: ignore[arg-type]

    broadcaster = StateBroadcaster(server, lobby)
    assert broadcaster.server is server
    assert broadcaster.lobby is lobby
    assert broadcaster.error_responder is None

    with pytest.raises(TypeError, match="error_responder"):
        broadcaster.set_error_responder("invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="router"):
        broadcaster.attach_to_router(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="error_responder"):
        broadcaster.attach_to_router(router, error_responder="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="state"):
        broadcaster.broadcast_state(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="result"):
        broadcaster.broadcast_game_over(None)  # type: ignore[arg-type]


def test_attach_to_router_preserves_existing_error_notifier_unless_specified() -> None:
    captured: list[tuple[str | None, str, str]] = []
    existing_notifier = lambda conn, code, msg: captured.append((conn.player_id, code, msg))

    cfg = GameConfig(deck_size=52, initial_hand_size=3, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    engine = FakeGameEngine(config=cfg)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, engine, lobby, error_notifier=existing_notifier)

    broadcaster = StateBroadcaster(server, lobby)
    broadcaster.attach_to_router(router)

    with server:
        with CardyClient() as c1:
            c1.connect(server.host, server.port, "Alice")
            c1.send_start_game()  # Rejected: NOT_ENOUGH_PLAYERS
            assert wait_until(lambda: len(captured) == 1)
            assert captured[0] == ("player-1", "NOT_ENOUGH_PLAYERS", captured[0][2])

    # Now attach with an explicit error_responder override
    override_captured: list[str] = []
    broadcaster.attach_to_router(
        router,
        error_responder=lambda _conn, code, _msg: override_captured.append(code),
    )
    with server:
        with CardyClient() as c1:
            c1.connect(server.host, server.port, "Alice2")
            c1.send_start_game()
            assert wait_until(lambda: override_captured == ["NOT_ENOUGH_PLAYERS"])


# ---------------------------------------------------------------------------
# Lobby Broadcasts (#23)
# ---------------------------------------------------------------------------


def test_broadcast_lobby_pushes_only_to_joined_clients_and_updates_on_join() -> None:
    server, _engine, lobby, _router, broadcaster = _make_session()
    with server:
        with raw_tcp_client(server.host, server.port) as (unjoined_sock, unjoined_reader):
            with CardyClient() as c1:
                c1.connect(server.host, server.port, "Alice")
                join_msg_1 = _recv_until_type(c1, MessageType.LOBBY_UPDATE)
                assert join_msg_1.payload == {
                    "phase": "LOBBY",
                    "host_id": "player-1",
                    "players": [{"player_id": "player-1", "username": "Alice", "is_host": True}],
                    "min_players": 2,
                    "max_players": 4,
                    "game_name": "broadcaster-test",
                }

                with CardyClient() as c2:
                    c2.connect(server.host, server.port, "Bob")
                    c1_lobby = _recv_until_type(c1, MessageType.LOBBY_UPDATE)
                    c2_lobby = _recv_until_type(c2, MessageType.LOBBY_UPDATE)

                    expected = {
                        "phase": "LOBBY",
                        "host_id": "player-1",
                        "players": [
                            {"player_id": "player-1", "username": "Alice", "is_host": True},
                            {"player_id": "player-2", "username": "Bob", "is_host": False},
                        ],
                        "min_players": 2,
                        "max_players": 4,
                        "game_name": "broadcaster-test",
                    }
                    assert c1_lobby.payload == expected
                    assert c2_lobby.payload == expected

                    # Direct broadcast_lobby call reaches both joined clients, skips unjoined
                    delivered = broadcaster.broadcast_lobby()
                    assert delivered == 2
                    assert _recv_until_type(c1, MessageType.LOBBY_UPDATE).payload == expected
                    assert _recv_until_type(c2, MessageType.LOBBY_UPDATE).payload == expected
                    assert lobby.player_count == 2

                    unjoined_sock.settimeout(0.1)
                    with pytest.raises(TimeoutError):
                        unjoined_reader.recv_message(unjoined_sock)


# ---------------------------------------------------------------------------
# Individualized STATE_UPDATE Broadcasts on START_GAME and ACTION
# ---------------------------------------------------------------------------


def test_start_game_and_valid_play_card_broadcast_individualized_states() -> None:
    hands = {
        "player-1": ["alice-1", "alice-2", "alice-3"],
        "player-2": ["bob-1", "bob-2"],
        "player-3": ["carol-1", "carol-2"],
    }
    server, _engine, _lobby, _router, _broadcaster = _make_session(hands=hands)

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")

            # Drain lobby updates
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            c1.poll_messages()
            c2.poll_messages()
            c3.poll_messages()

            # Host starts the game -> individualized STATE_UPDATE pushed to all 3 players
            c1.send_start_game()
            s1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            s2 = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            s3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload

            assert s1["phase"] == "PLAYING"
            assert s1["active_player_id"] == "player-1"
            assert s1["table"] == {"cards": [], "top_card": None, "count": 0}
            assert s1["you"] == {
                "player_id": "player-1",
                "username": "Alice",
                "hand": [
                    wire_card("alice-1"),
                    wire_card("alice-2"),
                    wire_card("alice-3"),
                ], "available_actions": [
                    {"action_type": "play", "kind": "card_selection", "style": "primary",
                     "choice_id": None, "options": [], "label": "Play Card", "playable_card_ids": ["alice-1", "alice-2", "alice-3"], "min_cards": 1, "max_cards": 3, "params_schema": None},
                    {"action_type": "pass", "kind": "simple", "style": "secondary",
                     "choice_id": None, "options": [], "label": "Pass", "playable_card_ids": [], "min_cards": None, "max_cards": None, "params_schema": None},
                ],
            }
            assert s1["players"] == [
                {"player_id": "player-1", "username": "Alice", "card_count": 3, "is_active": True, "tags": []},
                {"player_id": "player-2", "username": "Bob", "card_count": 2, "is_active": False, "tags": []},
                {"player_id": "player-3", "username": "Carol", "card_count": 2, "is_active": False, "tags": []},
            ]

            assert s2["you"] == {
                "player_id": "player-2",
                "username": "Bob",
                "hand": [wire_card("bob-1"), wire_card("bob-2")], "available_actions": [],
            }
            assert s3["you"] == {
                "player_id": "player-3",
                "username": "Carol",
                "hand": [wire_card("carol-1"), wire_card("carol-2")], "available_actions": [],
            }

            # Verify strict hand secrecy in serialized JSON
            s1_json = json.dumps(s1)
            for secret in ("bob-1", "bob-2", "carol-1", "carol-2"):
                assert secret not in s1_json
            s2_json = json.dumps(s2)
            for secret in ("alice-1", "alice-2", "alice-3", "carol-1", "carol-2"):
                assert secret not in s2_json
            s3_json = json.dumps(s3)
            for secret in ("alice-1", "alice-2", "alice-3", "bob-1", "bob-2"):
                assert secret not in s3_json

            # Alice plays valid card "alice-2" -> all 3 receive updated individualized STATE_UPDATE
            c1.send_action("play", {"card_ids": ["alice-2"]})
            u1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            u2 = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            u3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload

            for u in (u1, u2, u3):
                assert u["active_player_id"] == "player-2"
                assert u["table"] == {
                    "cards": [wire_card("alice-2")],
                    "top_card": wire_card("alice-2"),
                    "count": 1,
                }
                assert u["players"] == [
                    {"player_id": "player-1", "username": "Alice", "card_count": 2, "is_active": False, "tags": []},
                    {"player_id": "player-2", "username": "Bob", "card_count": 2, "is_active": True, "tags": []},
                    {"player_id": "player-3", "username": "Carol", "card_count": 2, "is_active": False, "tags": []},
                ]

            assert u1["you"]["hand"] == [wire_card("alice-1"), wire_card("alice-3")]
            assert u2["you"]["hand"] == [wire_card("bob-1"), wire_card("bob-2")]
            assert u3["you"]["hand"] == [wire_card("carol-1"), wire_card("carol-2")]


def test_rejected_moves_do_not_trigger_state_broadcast() -> None:
    hands = {"player-1": ["a1", "a2"], "player-2": ["b1", "b2"]}
    server, _engine, _lobby, _router, _broadcaster = _make_session(hands=hands)

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            c1.poll_messages()
            c2.poll_messages()

            # Bob plays out of turn -> ERROR only to Bob, NO STATE_UPDATE anywhere
            c2.send_action("play", {"card_ids": ["b1"]})
            err_turn = _recv_until_type(c2, MessageType.ERROR)
            assert err_turn.payload["code"] == "OUT_OF_TURN"
            _assert_no_message_of_type(c1, MessageType.STATE_UPDATE)
            _assert_no_message_of_type(c2, MessageType.STATE_UPDATE)

            # Alice plays unknown card -> ERROR only to Alice, NO STATE_UPDATE anywhere
            c1.send_action("play", {"card_ids": ["missing-card"]})
            err_card = _recv_until_type(c1, MessageType.ERROR)
            assert err_card.payload["code"] == "INVALID_CARD"
            _assert_no_message_of_type(c1, MessageType.STATE_UPDATE)
            _assert_no_message_of_type(c2, MessageType.STATE_UPDATE)


# ---------------------------------------------------------------------------
# GAME_OVER Broadcasts
# ---------------------------------------------------------------------------


def test_winning_move_broadcasts_game_over_to_all_joined_clients() -> None:
    hands = {"player-1": ["last-card"], "player-2": ["b1", "b2"]}
    server, _engine, lobby, _router, _broadcaster = _make_session(hands=hands)

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            c1.send_action("play", {"card_ids": ["last-card"]})
            overs = []
            for client in (c1, c2):
                last = _recv_until_type(client, MessageType.STATE_UPDATE).payload
                assert last["phase"] == "FINISHED"
                assert last["you"]["player_id"] == client.player_id
                after = client.receive(timeout=3.0)
                assert after is not None and after.type is MessageType.GAME_OVER
                overs.append(after.payload)
            go1, go2 = overs
            expected = {
                "phase": "FINISHED",
                "reason": "empty_hand",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert go1 == expected
            assert go2 == expected
            assert lobby.phase is GamePhase.FINISHED


def test_broadcast_game_over_resolves_winner_username_from_lobby_fallback() -> None:
    server, _engine, lobby, _router, broadcaster = _make_session()
    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            # Empty players in post-game state snapshot -> lobby fallback supplies winner_username
            empty_post_state = FakeGameState(
                phase=GamePhase.FINISHED,
                players=(),
                table=FakeTable(),
                active_player_id=None,
                winner_id="player-2",
            )
            result = EngineResult(
                state=empty_post_state,
                game_over=True,
                winner_id="player-2",
                reason="forfeit",
            )
            delivered = broadcaster.broadcast_game_over(result)
            assert delivered == 2
            assert lobby.get_player("player-2") is not None

            expected = {
                "phase": "FINISHED",
                "reason": "forfeit",
                "winner_id": "player-2",
                "winner_username": "Bob",
            }
            # Neither player is in the final state, so no STATE_UPDATE comes first.
            for client in (c1, c2):
                message = client.receive(timeout=3.0)
                # A second lobby update from the joins may still be queued.
                while message is not None and message.type is MessageType.LOBBY_UPDATE:
                    message = client.receive(timeout=3.0)
                assert message is not None and message.type is MessageType.GAME_OVER
                assert message.payload == expected


# ---------------------------------------------------------------------------
# Edge Cases & Mid-Broadcast Dropped-Client Resilience
# ---------------------------------------------------------------------------


def test_broadcast_state_skips_unjoined_unknown_and_already_disconnected_players() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, engine, _lobby, _router, broadcaster = _make_session(hands=hands)

    with server:
        with raw_tcp_client(server.host, server.port) as (unjoined_sock, unjoined_reader):
            with CardyClient() as c1, CardyClient() as c2:
                c1.connect(server.host, server.port, "Alice")
                c2.connect(server.host, server.port, "Bob")
                _recv_until_type(c1, MessageType.LOBBY_UPDATE)
                _recv_until_type(c2, MessageType.LOBBY_UPDATE)
                c1.poll_messages()
                c2.poll_messages()

                # Add a stale/unknown joined connection not present in engine state
                with server._lock:
                    server._connections["conn-unknown"] = ClientConnection(
                        conn_id="conn-unknown",
                        sock=_BrokenSocket(),  # type: ignore[arg-type]
                        addr=("127.0.0.1", 0),
                        player_id="player-unknown",
                        username="Ghost",
                        joined=True,
                    )

                # Engine state has player-3 ("Carol") who is NOT connected to server
                state = engine.start_game(
                    [("player-1", "Alice"), ("player-2", "Bob"), ("player-3", "Carol")]
                )

                delivered = broadcaster.broadcast_state(state)
                assert delivered == 2

                s1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
                s2 = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
                assert s1["you"]["hand"] == [wire_card("a1"), wire_card("a2")]
                assert s2["you"]["hand"] == [wire_card("b1"), wire_card("b2")]

                # Unjoined connection received nothing
                unjoined_sock.settimeout(0.1)
                with pytest.raises(TimeoutError):
                    unjoined_reader.recv_message(unjoined_sock)

                # Clean up synthetic connection entry before server shutdown
                with server._lock:
                    server._connections.pop("conn-unknown", None)


def test_mid_broadcast_dropped_socket_does_not_crash_or_block_other_clients() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, engine, _lobby, _router, broadcaster = _make_session(hands=hands)

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")

            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            c1.poll_messages()
            c2.poll_messages()
            c3.poll_messages()

            # Simulate player-2's socket breaking mid-broadcast before disconnect cleanup
            p2_conn = server.get_connection_by_player("player-2")
            assert p2_conn is not None
            with p2_conn._send_lock:
                real_p2_sock = p2_conn.sock
                p2_conn.sock = _BrokenSocket(ConnectionResetError("client dropped mid-broadcast"))  # type: ignore[assignment]

            try:
                # 1. broadcast_lobby survives broken player-2 socket and delivers to Alice & Carol
                assert broadcaster.broadcast_lobby() == 2
                _recv_until_type(c1, MessageType.LOBBY_UPDATE)
                _recv_until_type(c3, MessageType.LOBBY_UPDATE)

                # 2. broadcast_state survives broken player-2 socket and delivers individualized state to Alice & Carol
                state = engine.start_game(
                    [("player-1", "Alice"), ("player-2", "Bob"), ("player-3", "Carol")]
                )
                assert broadcaster.broadcast_state(state) == 2

                s1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
                s3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
                assert s1["you"]["hand"] == [wire_card("a1"), wire_card("a2")]
                assert s3["you"]["hand"] == [wire_card("c1"), wire_card("c2")]

                # 3. broadcast_game_over survives broken player-2 socket and delivers to Alice & Carol
                result = EngineResult(
                    state=FakeGameState(
                        phase=GamePhase.FINISHED,
                        players=(
                            FakePlayer("player-1", "Alice", FakeHand([FakeCard("a1")])),
                            FakePlayer("player-3", "Carol", FakeHand([FakeCard("c1")])),
                        ),
                        table=FakeTable([FakeCard("b1")]),
                        active_player_id=None,
                        winner_id="player-1",
                    ),
                    game_over=True,
                    winner_id="player-1",
                    reason="empty_hand",
                )
                assert broadcaster.broadcast_game_over(result) == 2
                for client in (c1, c3):
                    last = _recv_until_type(client, MessageType.STATE_UPDATE).payload
                    assert last["phase"] == "FINISHED"
                    over = client.receive(timeout=3.0)
                    assert over is not None and over.type is MessageType.GAME_OVER
                    assert over.payload["winner_id"] == "player-1"
                assert server.is_running is True
            finally:
                with p2_conn._send_lock:
                    p2_conn.sock = real_p2_sock


def test_concurrent_broadcasts_are_thread_safe_and_consistent() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
    }
    server, engine, _lobby, _router, broadcaster = _make_session(hands=hands)

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            c1.poll_messages()
            c2.poll_messages()

            state = engine.start_game([("player-1", "Alice"), ("player-2", "Bob")])
            num_workers = 6
            barrier = threading.Barrier(num_workers)
            errors: list[BaseException] = []
            counts: list[int] = []
            lock = threading.Lock()

            def _worker(idx: int) -> None:
                try:
                    barrier.wait(timeout=3.0)
                    if idx % 2 == 0:
                        sent = broadcaster.broadcast_state(state)
                    else:
                        sent = broadcaster.broadcast_lobby()
                    with lock:
                        counts.append(sent)
                except BaseException as exc:  # pragma: no cover - diagnostic capture
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(num_workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            assert not errors
            assert counts == [2] * num_workers

            c1_msgs: list[WireMessage] = []
            c2_msgs: list[WireMessage] = []
            assert wait_until(
                lambda: (
                    c1_msgs.extend(c1.poll_messages()) or len(c1_msgs) >= num_workers
                )
            )
            assert wait_until(
                lambda: (
                    c2_msgs.extend(c2.poll_messages()) or len(c2_msgs) >= num_workers
                )
            )
            assert len(c1_msgs) == num_workers
            assert len(c2_msgs) == num_workers
            assert sum(1 for m in c1_msgs if m.type is MessageType.STATE_UPDATE) == 3
            assert sum(1 for m in c1_msgs if m.type is MessageType.LOBBY_UPDATE) == 3
            for m in c1_msgs:
                if m.type is MessageType.STATE_UPDATE:
                    assert m.payload["you"]["player_id"] == "player-1"
            for m in c2_msgs:
                if m.type is MessageType.STATE_UPDATE:
                    assert m.payload["you"]["player_id"] == "player-2"

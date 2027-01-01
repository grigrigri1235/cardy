"""Unit tests for DisconnectCoordinator & disconnected player removal (Issue #27)."""

from __future__ import annotations

import json
import socket
import struct
import sys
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
from cardy.contracts.errors import EngineError, PlayerNotFoundError
from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.client import CardyClient
from cardy.networking.disconnect import DisconnectCoordinator
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer, ClientConnection
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message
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
    host: str, port: int, timeout: float = 3.0
) -> Iterator[tuple[socket.socket, FrameReader]]:
    """Open a raw loopback TCP socket + FrameReader."""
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


def _enable_rst_linger(sock: socket.socket) -> None:
    """Configure SO_LINGER(1, 0) so closing *sock* sends an immediate TCP RST."""
    fmt = "HH" if sys.platform == "win32" else "ii"
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(fmt, 1, 0))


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
    """Wait for and return the next wire message of *msg_type* on *client*."""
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
    client: CardyClient, msg_type: MessageType, wait_seconds: float = 0.12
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
    host_token: str | None = None,
    game_over_handler: Any = None,
    use_router: bool = True,
) -> tuple[
    CardyServer,
    FakeGameEngine,
    LobbyManager,
    StateBroadcaster,
    DisconnectCoordinator,
    GameSessionRouter | None,
]:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=cards_per_player,
        min_players=min_players,
        max_players=max_players,
        game_name="disconnect-test",
    )
    server = CardyServer(socket_timeout=0.05, host_token=host_token)
    engine = FakeGameEngine(config=cfg, hands=hands, cards_per_player=cards_per_player)
    lobby = LobbyManager(cfg, host_token=host_token)
    broadcaster = StateBroadcaster(server, lobby)
    coordinator = DisconnectCoordinator(
        server,
        lobby,
        engine,
        broadcaster,
        game_over_handler=game_over_handler,
    )
    router: GameSessionRouter | None = None
    if use_router:
        router = GameSessionRouter(server, engine, lobby)
        broadcaster.attach_to_router(router)
        coordinator.attach_to_router(router)
    else:
        server.set_on_disconnect(coordinator.handle_disconnect)
    return server, engine, lobby, broadcaster, coordinator, router


# ---------------------------------------------------------------------------
# Constructor & Configuration Validation
# ---------------------------------------------------------------------------


def test_constructor_and_mutator_validation() -> None:
    cfg = GameConfig(deck_size=52, initial_hand_size=3, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    lobby = LobbyManager(cfg)
    engine = FakeGameEngine(config=cfg)
    broadcaster = StateBroadcaster(server, lobby)
    router = GameSessionRouter(server, engine, lobby)

    with pytest.raises(ValueError, match="server"):
        DisconnectCoordinator(None, lobby, engine, broadcaster)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="lobby"):
        DisconnectCoordinator(server, None, engine, broadcaster)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="engine"):
        DisconnectCoordinator(server, lobby, None, broadcaster)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="broadcaster"):
        DisconnectCoordinator(server, lobby, engine, None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="game_over_handler"):
        DisconnectCoordinator(
            server, lobby, engine, broadcaster, game_over_handler="bad"  # type: ignore[arg-type]
        )

    coordinator = DisconnectCoordinator(server, lobby, engine, broadcaster)
    assert coordinator.server is server
    assert coordinator.lobby is lobby
    assert coordinator.engine is engine
    assert coordinator.broadcaster is broadcaster
    assert coordinator.game_over_handler is None

    with pytest.raises(TypeError, match="game_over_handler"):
        coordinator.set_game_over_handler("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="engine"):
        coordinator.set_engine(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="router"):
        coordinator.attach_to_router(None)  # type: ignore[arg-type]

    handler = lambda _res: None
    new_engine = FakeGameEngine(config=cfg)
    coordinator.set_engine(new_engine)
    assert coordinator.engine is new_engine
    coordinator.attach_to_router(router, game_over_handler=handler)
    assert coordinator.game_over_handler is handler


# ---------------------------------------------------------------------------
# Lobby Disconnects (Direct Coordinator & Router Integration)
# ---------------------------------------------------------------------------


def test_lobby_disconnect_direct_removes_player_promotes_host_and_broadcasts() -> None:
    server, _engine, lobby, broadcaster, coordinator, _router = _make_session(
        use_router=False
    )

    with server:
        with raw_tcp_client(server.host, server.port) as (s1, r1):
            send_message(s1, make_message(MessageType.JOIN, {"username": "Alice"}))
            assert r1.recv_message(s1)["type"] == "WELCOME"

            with raw_tcp_client(server.host, server.port) as (s2, r2):
                send_message(s2, make_message(MessageType.JOIN, {"username": "Bob"}))
                assert r2.recv_message(s2)["type"] == "WELCOME"

                with raw_tcp_client(server.host, server.port) as (s3, r3):
                    send_message(s3, make_message(MessageType.JOIN, {"username": "Carol"}))
                    assert r3.recv_message(s3)["type"] == "WELCOME"

                    # Register connections into LobbyManager matching server identities
                    for pid in ("player-1", "player-2", "player-3"):
                        conn = server.get_connection_by_player(pid)
                        assert conn is not None and conn.username is not None
                        reg = lobby.register_player(conn.conn_id, conn.username)
                        server.assign_player_identity(
                            conn.conn_id,
                            reg.player_id,
                            reg.username,
                            is_host=reg.is_host,
                        )
                    broadcaster.broadcast_lobby()
                    assert r1.recv_message(s1)["type"] == "LOBBY_UPDATE"
                    assert r2.recv_message(s2)["type"] == "LOBBY_UPDATE"
                    assert r3.recv_message(s3)["type"] == "LOBBY_UPDATE"

                    # Non-host Carol drops abruptly -> Alice remains host, Bob & Alice get LOBBY_UPDATE
                    _enable_rst_linger(s3)
                    s3.close()

                    assert wait_until(lambda: lobby.player_count == 2)
                    assert lobby.host_id == "player-1"
                    msg_s1 = r1.recv_message(s1)
                    msg_s2 = r2.recv_message(s2)
                    expected_after_carol = {
                        "phase": "LOBBY",
                        "host_id": "player-1",
                        "players": [
                            {"player_id": "player-1", "username": "Alice", "is_host": True},
                            {"player_id": "player-2", "username": "Bob", "is_host": False},
                        ],
                        "min_players": 2,
                        "max_players": 4,
                        "game_name": "disconnect-test",
                    }
                    assert msg_s1 == {"type": "LOBBY_UPDATE", "payload": expected_after_carol}
                    assert msg_s2 == {"type": "LOBBY_UPDATE", "payload": expected_after_carol}

                    # Host Alice drops -> Bob promoted in LobbyManager AND CardyServer
                    _enable_rst_linger(s1)
                    s1.close()

                    assert wait_until(lambda: lobby.player_count == 1)
                    assert lobby.host_id == "player-2"
                    bob_conn = server.get_connection_by_player("player-2")
                    assert bob_conn is not None and bob_conn.is_host is True
                    msg_bob = r2.recv_message(s2)
                    assert msg_bob == {
                        "type": "LOBBY_UPDATE",
                        "payload": {
                            "phase": "LOBBY",
                            "host_id": "player-2",
                            "players": [
                                {"player_id": "player-2", "username": "Bob", "is_host": True}
                            ],
                            "min_players": 2,
                            "max_players": 4,
                            "game_name": "disconnect-test",
                        },
                    }


def test_lobby_host_disconnect_with_host_token_does_not_promote_non_host() -> None:
    server, _engine, lobby, _broadcaster, _coordinator, _router = _make_session(
        host_token="secret-host-token",
        use_router=True,
    )
    with server:
        with CardyClient() as c_host, CardyClient() as c_guest:
            c_host.connect(server.host, server.port, "Alice", host_token="secret-host-token")
            c_guest.connect(server.host, server.port, "Bob")
            _recv_until_type(c_guest, MessageType.LOBBY_UPDATE)

            c_host.close()
            lobby_msg = _recv_until_type(c_guest, MessageType.LOBBY_UPDATE)
            assert lobby_msg.payload == {
                "phase": "LOBBY",
                "host_id": None,
                "players": [{"player_id": "player-2", "username": "Bob", "is_host": False}],
                "min_players": 2,
                "max_players": 4,
                "game_name": "disconnect-test",
            }
            assert lobby.host_id is None
            bob_conn = server.get_connection_by_player("player-2")
            assert bob_conn is not None and bob_conn.is_host is False


# ---------------------------------------------------------------------------
# Mid-Game Disconnects (3 Players -> Turn Rotation & State Sync)
# ---------------------------------------------------------------------------


def test_midgame_active_player_disconnect_advances_turn_and_continues_play() -> None:
    hands = {
        "player-1": ["a1", "a2", "a3"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, engine, lobby, _broadcaster, _coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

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

            c1.send_start_game()
            s1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)
            assert s1["active_player_id"] == "player-1"

            # Abruptly drop active player Alice (player-1) via TCP RST
            assert c1._sock is not None
            _enable_rst_linger(c1._sock)
            c1._sock.close()

            assert wait_until(lambda: lobby.player_count == 2)
            assert lobby.get_player("player-1") is None
            assert [p.player_id for p in engine.get_state().players] == ["player-2", "player-3"]
            assert engine.get_state().active_player_id == "player-2"

            # Remaining 2 clients receive individualized STATE_UPDATE with Alice removed
            u2 = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            u3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload

            expected_players = [
                {"player_id": "player-2", "username": "Bob", "card_count": 2, "is_active": True, "tags": []},
                {"player_id": "player-3", "username": "Carol", "card_count": 2, "is_active": False, "tags": []},
            ]
            assert u2["phase"] == "PLAYING"
            assert u2["active_player_id"] == "player-2"
            assert u2["players"] == expected_players
            assert u2["you"] == {
                "player_id": "player-2",
                "username": "Bob",
                "hand": [wire_card("b1"), wire_card("b2")],
                "available_actions": [
                    {"action_type": "play", "kind": "card_selection", "style": "primary",
                     "choice_id": None, "options": [], "label": "Play Card", "playable_card_ids": ["b1", "b2"],
                     "min_cards": 1, "max_cards": 2, "params_schema": None},
                    {"action_type": "pass", "kind": "simple", "style": "secondary",
                     "choice_id": None, "options": [], "label": "Pass", "playable_card_ids": [],
                     "min_cards": None, "max_cards": None, "params_schema": None},
                ],
            }

            assert u3["phase"] == "PLAYING"
            assert u3["active_player_id"] == "player-2"
            assert u3["players"] == expected_players
            assert u3["you"] == {
                "player_id": "player-3",
                "username": "Carol",
                "hand": [wire_card("c1"), wire_card("c2")], "available_actions": [],
            }

            # Verify hand secrecy
            assert "c1" not in json.dumps(u2)
            assert "b1" not in json.dumps(u3)

            # Remaining players continue playing normally: Carol out-of-turn fails, Bob plays -> Carol's turn
            c3.send_action("play", {"card_ids": ["c1"]})
            err = _recv_until_type(c3, MessageType.ERROR).payload
            assert err["code"] == "OUT_OF_TURN"

            c2.send_action("play", {"card_ids": ["b1"]})
            after_b1_c2 = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            after_b1_c3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            assert after_b1_c2["active_player_id"] == "player-3"
            assert after_b1_c3["active_player_id"] == "player-3"
            assert after_b1_c2["table"]["top_card"] == wire_card("b1")
            assert after_b1_c3["you"]["hand"] == [wire_card("c1"), wire_card("c2")]

            # Carol plays next card -> turn returns to Bob
            c3.send_action("play", {"card_ids": ["c1"]})
            after_c1_c2 = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            after_c1_c3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            assert after_c1_c2["active_player_id"] == "player-2"
            assert after_c1_c3["active_player_id"] == "player-2"
            assert after_c1_c3["table"]["top_card"] == wire_card("c1")


def test_midgame_non_active_player_disconnect_preserves_active_turn_and_continues() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, engine, lobby, _broadcaster, _coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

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

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)

            # Active player is Alice (player-1). Non-active player Bob (player-2) disconnects.
            c2.close()

            assert wait_until(lambda: lobby.player_count == 2)
            assert [p.player_id for p in engine.get_state().players] == ["player-1", "player-3"]
            assert engine.get_state().active_player_id == "player-1"

            u1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            u3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload

            for u in (u1, u3):
                assert u["active_player_id"] == "player-1"
                assert u["players"] == [
                    {"player_id": "player-1", "username": "Alice", "card_count": 2, "is_active": True, "tags": []},
                    {"player_id": "player-3", "username": "Carol", "card_count": 2, "is_active": False, "tags": []},
                ]

            # Alice plays her cards and wins the game cleanly with Carol remaining
            c1.send_action("play", {"card_ids": ["a1"]})
            next_u1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            next_u3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            assert next_u1["active_player_id"] == "player-3"
            assert next_u3["active_player_id"] == "player-3"

            c3.send_action("play", {"card_ids": ["c1"]})
            assert _recv_until_type(c1, MessageType.STATE_UPDATE).payload["active_player_id"] == "player-1"
            _recv_until_type(c3, MessageType.STATE_UPDATE)

            c1.send_action("play", {"card_ids": ["a2"]})
            go1 = _recv_until_type(c1, MessageType.GAME_OVER).payload
            go3 = _recv_until_type(c3, MessageType.GAME_OVER).payload
            assert go1["winner_id"] == "player-1"
            assert go1 == go3
            assert lobby.phase is GamePhase.FINISHED


# ---------------------------------------------------------------------------
# Mid-Game Disconnect Dropping Below Minimum Players (< 2) -> GAME_OVER
# ---------------------------------------------------------------------------


def test_midgame_disconnect_to_one_player_broadcasts_game_over_forfeit() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
    }
    server, engine, lobby, _broadcaster, _coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            c1.poll_messages()
            c2.poll_messages()

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            # Bob drops -> only Alice remains (< 2) -> forfeit GAME_OVER to Alice
            assert c2._sock is not None
            _enable_rst_linger(c2._sock)
            c2._sock.close()

            go1 = _recv_until_type(c1, MessageType.GAME_OVER).payload
            assert go1 == {
                "phase": "FINISHED",
                "reason": "insufficient_players",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert lobby.phase is GamePhase.FINISHED
            assert engine.get_state().phase is GamePhase.FINISHED
            assert engine.get_state().winner_id == "player-1"

            # Alice later disconnects in FINISHED phase -> clean no-op without crash
            c1.close()
            assert wait_until(lambda: server.connection_count == 0)
            assert server.is_running is True


def test_midgame_disconnect_game_over_invokes_custom_handler_outside_lock() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
    }
    handler_calls: list[tuple[EngineResult, GamePhase]] = []
    lock_free_verified = threading.Event()

    server, engine, lobby, broadcaster, coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

    def custom_game_over(result: EngineResult) -> None:
        # Verify DisconnectCoordinator's lock is NOT held while handler runs.
        probe_done = threading.Event()

        def _probe() -> None:
            _ = coordinator.engine
            probe_done.set()

        t = threading.Thread(target=_probe)
        t.start()
        t.join(timeout=1.0)
        if probe_done.is_set():
            lock_free_verified.set()
        broadcaster.broadcast_game_over(result, result.state)
        handler_calls.append((result, lobby.phase))

    coordinator.set_game_over_handler(custom_game_over)

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            # Host Alice disconnects -> Bob wins by forfeit
            c1.close()

            assert wait_until(lambda: len(handler_calls) == 1)
            assert lock_free_verified.is_set()
            res, phase_at_call = handler_calls[0]
            assert res.game_over is True
            assert res.winner_id == "player-2"
            assert res.reason == "insufficient_players"
            assert phase_at_call is GamePhase.FINISHED

            go2 = _recv_until_type(c2, MessageType.GAME_OVER).payload
            assert go2 == {
                "phase": "FINISHED",
                "reason": "insufficient_players",
                "winner_id": "player-2",
                "winner_username": "Bob",
            }
            assert engine.get_state().winner_id == "player-2"


# ---------------------------------------------------------------------------
# Edge Cases: Unjoined, Duplicate, Unknown, EngineError & FINISHED Phase
# ---------------------------------------------------------------------------


def test_unjoined_duplicate_unknown_and_finished_disconnects_do_not_crash() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, _engine, lobby, _broadcaster, coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)

            # Unjoined connection drops during LOBBY -> no error or crash
            with raw_tcp_client(server.host, server.port):
                assert wait_until(lambda: server.connection_count == 4)
            assert wait_until(lambda: server.connection_count == 3)
            assert lobby.player_count == 3

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)
            c1.poll_messages()
            c2.poll_messages()
            c3.poll_messages()

            # Unjoined probe drops during PLAYING -> ignored, no STATE_UPDATE broadcast
            with raw_tcp_client(server.host, server.port):
                assert wait_until(lambda: server.connection_count == 4)
            assert wait_until(lambda: server.connection_count == 3)
            _assert_no_message_of_type(c1, MessageType.STATE_UPDATE)
            _assert_no_message_of_type(c2, MessageType.STATE_UPDATE)
            _assert_no_message_of_type(c3, MessageType.STATE_UPDATE)

            # Defensive None / unknown / blank calls
            coordinator.handle_disconnect(None)  # type: ignore[arg-type]
            assert coordinator.remove_player("") is None
            assert coordinator.remove_player("   ") is None
            assert coordinator.remove_player("player-unknown") is None

            # Capture Carol's connection, disconnect Carol, then fire duplicate handle_disconnect
            carol_conn = server.get_connection_by_player("player-3")
            assert carol_conn is not None
            c3.close()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            # Duplicate handle_disconnect catches PlayerNotFoundError & emits nothing extra
            coordinator.handle_disconnect(carol_conn)
            _assert_no_message_of_type(c1, MessageType.STATE_UPDATE)
            _assert_no_message_of_type(c2, MessageType.STATE_UPDATE)

            # Transition to FINISHED and verify late disconnect does not trigger GAME_OVER or remove_player
            lobby.set_phase(GamePhase.FINISHED)
            bob_conn = server.get_connection_by_player("player-2")
            assert bob_conn is not None
            coordinator.handle_disconnect(bob_conn)
            _assert_no_message_of_type(c1, MessageType.GAME_OVER)
            assert server.is_running is True


def test_engine_error_and_player_not_found_resilience_in_remove_player() -> None:
    class _ExplodingEngine:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc
            self.calls: list[str] = []

        def start_game(self, players: Any) -> GameStateProtocol:
            raise NotImplementedError

        def handle_action(self, action: GameAction) -> EngineResult:
            raise NotImplementedError

        def remove_player(self, player_id: str) -> EngineResult:
            self.calls.append(player_id)
            raise self._exc

        def get_state(self) -> GameStateProtocol:
            return FakeGameState(
                phase=GamePhase.PLAYING,
                players=(),
                table=FakeTable(),
                active_player_id=None,
                winner_id=None,
            )

    cfg = GameConfig(deck_size=52, initial_hand_size=3, min_players=2, max_players=4)
    for exc in (PlayerNotFoundError("missing"), EngineError("boom", code="ENGINE_FAIL")):
        server = CardyServer(socket_timeout=0.05)
        lobby = LobbyManager(cfg)
        lobby.register_player("conn-1", "Alice")
        lobby.register_player("conn-2", "Bob")
        lobby.mark_started()
        engine = _ExplodingEngine(exc)
        broadcaster = StateBroadcaster(server, lobby)
        coordinator = DisconnectCoordinator(server, lobby, engine, broadcaster)

        assert coordinator.remove_player("player-2") is None
        assert engine.calls == ["player-2"]
        assert lobby.player_count == 1


def test_remove_player_helper_across_lobby_playing_and_finished() -> None:
    hands = {
        "player-1": ["a1"],
        "player-2": ["b1"],
        "player-3": ["c1"],
    }
    server, engine, lobby, _broadcaster, coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            # Remove unknown in LOBBY -> None
            assert coordinator.remove_player("no-such") is None

            # Connect Carol, start game, then call remove_player directly in PLAYING
            c3.connect(server.host, server.port, "Carol")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            c1.poll_messages()
            c2.poll_messages()

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)

            res1 = coordinator.remove_player("player-3")
            assert res1 is not None and res1.game_over is False
            assert _recv_until_type(c1, MessageType.STATE_UPDATE).payload["players"] == [
                {"player_id": "player-1", "username": "Alice", "card_count": 1, "is_active": True, "tags": []},
                {"player_id": "player-2", "username": "Bob", "card_count": 1, "is_active": False, "tags": []},
            ]
            assert _recv_until_type(c2, MessageType.STATE_UPDATE).payload["active_player_id"] == "player-1"

            # Remove Alice -> drops to 1 player -> game_over=True
            res2 = coordinator.remove_player("player-1")
            assert res2 is not None and res2.game_over is True
            assert res2.winner_id == "player-2"
            assert lobby.phase is GamePhase.FINISHED
            assert _recv_until_type(c2, MessageType.GAME_OVER).payload["winner_username"] == "Bob"

            # Further remove_player in FINISHED -> None, no engine call
            assert coordinator.remove_player("player-2") is None
            assert engine.get_state().phase is GamePhase.FINISHED


def test_concurrent_midgame_disconnects_are_thread_safe_and_emit_game_over() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, engine, lobby, _broadcaster, _coordinator, _router = _make_session(
        hands=hands,
        use_router=True,
    )

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            c1.poll_messages()

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)

            barrier = threading.Barrier(2)
            errors: list[BaseException] = []

            def _drop(client: CardyClient) -> None:
                try:
                    barrier.wait(timeout=3.0)
                    assert client._sock is not None
                    _enable_rst_linger(client._sock)
                    client._sock.close()
                except BaseException as exc:  # pragma: no cover - diagnostic capture
                    errors.append(exc)

            t2 = threading.Thread(target=_drop, args=(c2,))
            t3 = threading.Thread(target=_drop, args=(c3,))
            t2.start()
            t3.start()
            t2.join(timeout=5.0)
            t3.join(timeout=5.0)

            assert not errors
            go1 = _recv_until_type(c1, MessageType.GAME_OVER).payload
            assert go1["phase"] == "FINISHED"
            assert go1["winner_id"] == "player-1"
            assert go1["winner_username"] == "Alice"
            assert lobby.phase is GamePhase.FINISHED
            assert engine.get_state().phase is GamePhase.FINISHED
            assert wait_until(lambda: server.connection_count == 1)

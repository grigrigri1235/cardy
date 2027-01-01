"""Unit tests for CardyServer (Issue #17)."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from cardy.contracts.errors import OutOfTurnError
from cardy.networking.server import (
    CardyServer,
    ClientConnection,
    ServerConfig,
)
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message


@contextmanager
def raw_tcp_client(host: str, port: int, timeout: float = 3.0) -> Iterator[tuple[socket.socket, FrameReader]]:
    """Open a real loopback TCP socket + FrameReader for testing CardyServer."""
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


# ---------------------------------------------------------------------------
# Configuration & Lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"host": ""},
        {"host": "   "},
        {"port": -1},
        {"port": 65536},
        {"port": True},
        {"backlog": 0},
        {"max_frame_bytes": 0},
        {"socket_timeout": 0},
        {"socket_timeout": -0.5},
        {"host_token": ""},
    ],
)
def test_server_config_validation_rejects_invalid_values(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ServerConfig(**kwargs)


def test_server_binds_ephemeral_port_and_context_manager_stops_cleanly() -> None:
    with CardyServer(host="127.0.0.1", port=0, socket_timeout=0.05) as server:
        assert server.is_running is True
        assert server.address is not None
        assert server.host == "127.0.0.1"
        assert server.port > 0
        assert server.address == (server.host, server.port)

        with pytest.raises(RuntimeError, match="already running"):
            server.start()

    assert server.is_running is False
    # Calling stop() again is idempotent
    server.stop()
    assert server.is_running is False


def test_stop_before_start_is_safe() -> None:
    server = CardyServer(host="127.0.0.1", port=0)
    assert server.is_running is False
    assert server.address is None
    server.stop()
    assert server.is_running is False


# ---------------------------------------------------------------------------
# Default JOIN / WELCOME Handshake & host_token
# ---------------------------------------------------------------------------


def test_default_join_handshake_assigns_first_player_as_host() -> None:
    with CardyServer(socket_timeout=0.05) as server:
        with (
            raw_tcp_client(server.host, server.port) as (s1, r1),
            raw_tcp_client(server.host, server.port) as (s2, r2),
        ):
            send_message(s1, make_message(MessageType.JOIN, {"username": " Alice "}))
            welcome1 = r1.recv_message(s1)
            assert welcome1 == {
                "type": "WELCOME",
                "payload": {
                    "player_id": "player-1",
                    "username": "Alice",
                    "is_host": True,
                },
            }

            send_message(s2, make_message(MessageType.JOIN, {"username": "Bob"}))
            welcome2 = r2.recv_message(s2)
            assert welcome2 == {
                "type": "WELCOME",
                "payload": {
                    "player_id": "player-2",
                    "username": "Bob",
                    "is_host": False,
                },
            }

            assert server.connection_count == 2
            c1 = server.get_connection_by_player("player-1")
            c2 = server.get_connection_by_player("player-2")
            assert c1 is not None and c1.is_host is True and c1.username == "Alice"
            assert c2 is not None and c2.is_host is False and c2.username == "Bob"


def test_host_token_enforcement_in_default_handshake() -> None:
    with CardyServer(host_token="secret-host-123", socket_timeout=0.05) as server:
        with (
            raw_tcp_client(server.host, server.port) as (s_guest, r_guest),
            raw_tcp_client(server.host, server.port) as (s_bad, r_bad),
            raw_tcp_client(server.host, server.port) as (s_host, r_host),
            raw_tcp_client(server.host, server.port) as (s_dup, r_dup),
        ):
            # Guest joins first without token -> not host
            send_message(s_guest, make_message(MessageType.JOIN, {"username": "Guest"}))
            w_guest = r_guest.recv_message(s_guest)
            assert w_guest["type"] == "WELCOME"
            assert w_guest["payload"]["is_host"] is False

            # Wrong host_token -> ERROR
            send_message(
                s_bad,
                make_message(MessageType.JOIN, {"username": "Spoofer", "host_token": "wrong"}),
            )
            err_bad = r_bad.recv_message(s_bad)
            assert err_bad["type"] == "ERROR"
            assert err_bad["payload"]["code"] == "INVALID_HOST_TOKEN"

            # Valid host_token -> becomes host even though guest joined earlier
            send_message(
                s_host,
                make_message(
                    MessageType.JOIN,
                    {"username": "HostUser", "host_token": "secret-host-123"},
                ),
            )
            w_host = r_host.recv_message(s_host)
            assert w_host["type"] == "WELCOME"
            assert w_host["payload"]["is_host"] is True

            # Second client trying to claim host with same token -> ERROR
            send_message(
                s_dup,
                make_message(
                    MessageType.JOIN,
                    {"username": "SecondHost", "host_token": "secret-host-123"},
                ),
            )
            err_dup = r_dup.recv_message(s_dup)
            assert err_dup["type"] == "ERROR"
            assert err_dup["payload"]["code"] == "HOST_ALREADY_EXISTS"


def test_default_handshake_rejects_invalid_join_and_pre_join_commands() -> None:
    with CardyServer(socket_timeout=0.05) as server:
        with raw_tcp_client(server.host, server.port) as (sock, reader):
            # Non-JOIN first message
            send_message(sock, make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_ids": ["c1"]}}))
            err1 = reader.recv_message(sock)
            assert err1["type"] == "ERROR"
            assert err1["payload"]["code"] == "HANDSHAKE_REQUIRED"

            # Empty username
            send_message(sock, make_message(MessageType.JOIN, {"username": "   "}))
            err2 = reader.recv_message(sock)
            assert err2["type"] == "ERROR"
            assert err2["payload"]["code"] == "INVALID_JOIN"

            # Valid JOIN still succeeds on the same connection
            send_message(sock, make_message(MessageType.JOIN, {"username": "ValidPlayer"}))
            welcome = reader.recv_message(sock)
            assert welcome["type"] == "WELCOME"
            assert welcome["payload"]["username"] == "ValidPlayer"

            # Duplicate JOIN rejected
            send_message(sock, make_message(MessageType.JOIN, {"username": "ValidPlayer"}))
            err3 = reader.recv_message(sock)
            assert err3["type"] == "ERROR"
            assert err3["payload"]["code"] == "ALREADY_JOINED"


# ---------------------------------------------------------------------------
# Concurrent Connections, Routing Hooks & Broadcasting
# ---------------------------------------------------------------------------


def test_multiple_concurrent_clients_and_message_exchange() -> None:
    received: list[tuple[str, WireMessage]] = []
    recv_lock = threading.Lock()

    with CardyServer(socket_timeout=0.05) as server:
        def on_play_card(conn: ClientConnection, msg: WireMessage) -> None:
            with recv_lock:
                received.append((conn.player_id or "", msg))
            server.send_to_connection(
                conn.conn_id,
                MessageType.STATE_UPDATE,
                {"echo_card": msg.payload["payload"]["card_ids"][0], "player": conn.player_id},
            )

        server.register_handler(MessageType.ACTION, on_play_card)

        num_clients = 6
        start_barrier = threading.Barrier(num_clients)
        done_barrier = threading.Barrier(num_clients)
        results: list[dict[str, Any]] = []
        errors: list[BaseException] = []
        results_lock = threading.Lock()

        def client_worker(idx: int) -> None:
            try:
                with raw_tcp_client(server.host, server.port, timeout=5.0) as (sock, reader):
                    start_barrier.wait(timeout=3.0)
                    send_message(
                        sock,
                        make_message(MessageType.JOIN, {"username": f"Player-{idx}"}),
                    )
                    welcome = reader.recv_message(sock)
                    assert welcome is not None and welcome["type"] == "WELCOME"

                    card_id = f"card-{idx}"
                    send_message(
                        sock,
                        make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_ids": [card_id]}}),
                    )
                    state = reader.recv_message(sock)
                    assert state is not None and state["type"] == "STATE_UPDATE"
                    assert state["payload"]["echo_card"] == card_id

                    with results_lock:
                        results.append(welcome["payload"])
                    done_barrier.wait(timeout=3.0)
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                with results_lock:
                    errors.append(exc)

        threads = [threading.Thread(target=client_worker, args=(i,)) for i in range(num_clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=6.0)

        assert not errors
        assert len(results) == num_clients
        # Exactly one host assigned atomically despite simultaneous JOINs
        assert sum(1 for r in results if r["is_host"]) == 1
        assert len({r["player_id"] for r in results}) == num_clients
        assert len(received) == num_clients


def test_broadcast_raw_and_broadcast_per_connection() -> None:
    with CardyServer(socket_timeout=0.05) as server:
        with (
            raw_tcp_client(server.host, server.port) as (s1, r1),
            raw_tcp_client(server.host, server.port) as (s2, r2),
            raw_tcp_client(server.host, server.port) as (s_unjoined, r_unjoined),
        ):
            send_message(s1, make_message(MessageType.JOIN, {"username": "P1"}))
            send_message(s2, make_message(MessageType.JOIN, {"username": "P2"}))
            w1 = r1.recv_message(s1)
            w2 = r2.recv_message(s2)
            assert w1 is not None and w1["type"] == "WELCOME"
            assert w2 is not None and w2["type"] == "WELCOME"
            p1_id = w1["payload"]["player_id"]
            assert wait_until(lambda: server.connection_count == 3)

            # Broadcast only to joined clients
            sent = server.broadcast_raw(
                MessageType.LOBBY_UPDATE,
                {"players": ["P1", "P2"]},
                joined_only=True,
            )
            assert sent == 2
            assert r1.recv_message(s1)["type"] == "LOBBY_UPDATE"
            assert r2.recv_message(s2)["type"] == "LOBBY_UPDATE"

            # Per-connection customized broadcast
            sent_custom = server.broadcast_per_connection(
                lambda conn: (
                    MessageType.STATE_UPDATE,
                    {"you": conn.username},
                ),
                joined_only=True,
            )
            assert sent_custom == 2
            assert r1.recv_message(s1)["payload"] == {"you": "P1"}
            assert r2.recv_message(s2)["payload"] == {"you": "P2"}

            # Unjoined socket received nothing so far; send_to_player works
            assert server.send_to_player(p1_id, MessageType.GAME_OVER, {"reason": "done"})
            assert r1.recv_message(s1)["type"] == "GAME_OVER"

            # Unjoined socket still alive and can close cleanly
            s_unjoined.close()
            assert r_unjoined is not None


def test_handler_override_fallback_and_engine_error_translation() -> None:
    fallback_msgs: list[str] = []

    with CardyServer(
        socket_timeout=0.05,
        on_message=lambda _conn, msg: fallback_msgs.append(msg.type.value),
    ) as server:
        def failing_play(_conn: ClientConnection, _msg: WireMessage) -> None:
            raise OutOfTurnError("It is not your turn.")

        server.register_handler(MessageType.ACTION, failing_play)

        with raw_tcp_client(server.host, server.port) as (sock, reader):
            send_message(sock, make_message(MessageType.JOIN, {"username": "P1"}))
            assert reader.recv_message(sock)["type"] == "WELCOME"

            # EngineError from handler -> ERROR wire response with matching code
            send_message(sock, make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_ids": ["c1"]}}))
            err = reader.recv_message(sock)
            assert err == {
                "type": "ERROR",
                "payload": {
                    "code": "OUT_OF_TURN",
                    "message": "It is not your turn.",
                },
            }

            # Unregistered message goes to on_message fallback
            send_message(sock, make_message(MessageType.START_GAME, {}))
            assert wait_until(lambda: fallback_msgs == ["START_GAME"])

            # Unregister ACTION restores fallback handling
            server.unregister_handler(MessageType.ACTION)
            send_message(sock, make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_ids": ["c2"]}}))
            assert wait_until(lambda: fallback_msgs == ["START_GAME", "ACTION"])


def test_unexpected_handler_exception_returns_internal_error_without_crash() -> None:
    with CardyServer(socket_timeout=0.05) as server:
        def exploding_handler(_conn: ClientConnection, _msg: WireMessage) -> None:
            raise RuntimeError("boom")

        server.register_handler(MessageType.START_GAME, exploding_handler)

        with raw_tcp_client(server.host, server.port) as (sock, reader):
            send_message(sock, make_message(MessageType.JOIN, {"username": "P1"}))
            assert reader.recv_message(sock)["type"] == "WELCOME"

            send_message(sock, make_message(MessageType.START_GAME, {}))
            err = reader.recv_message(sock)
            assert err == {
                "type": "ERROR",
                "payload": {
                    "code": "INTERNAL_ERROR",
                    "message": "Internal server error.",
                },
            }
            assert server.is_running is True


def test_concurrent_broadcasts_preserve_frame_integrity() -> None:
    with CardyServer(socket_timeout=0.05) as server:
        with (
            raw_tcp_client(server.host, server.port, timeout=5.0) as (s1, r1),
            raw_tcp_client(server.host, server.port, timeout=5.0) as (s2, r2),
        ):
            send_message(s1, make_message(MessageType.JOIN, {"username": "A"}))
            send_message(s2, make_message(MessageType.JOIN, {"username": "B"}))
            assert r1.recv_message(s1)["type"] == "WELCOME"
            assert r2.recv_message(s2)["type"] == "WELCOME"

            def sender_worker(worker_id: int) -> None:
                for seq in range(25):
                    server.broadcast_raw(
                        MessageType.STATE_UPDATE,
                        {"worker": worker_id, "seq": seq},
                        joined_only=True,
                    )

            threads = [threading.Thread(target=sender_worker, args=(w,)) for w in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            received_1 = [r1.recv_message(s1) for _ in range(100)]
            received_2 = [r2.recv_message(s2) for _ in range(100)]
            assert all(m is not None and m["type"] == "STATE_UPDATE" for m in received_1)
            assert all(m is not None and m["type"] == "STATE_UPDATE" for m in received_2)


# ---------------------------------------------------------------------------
# Malformed Frames, Disconnects & Clean Shutdown
# ---------------------------------------------------------------------------


def test_malformed_and_oversized_frames_do_not_crash_server() -> None:
    with CardyServer(max_frame_bytes=128, socket_timeout=0.05) as server:
        with (
            raw_tcp_client(server.host, server.port) as (s_bad, r_bad),
            raw_tcp_client(server.host, server.port) as (s_good, r_good),
        ):
            # Invalid UTF-8
            s_bad.sendall(b"\xff\xfe\xfd\n")
            err1 = r_bad.recv_message(s_bad)
            assert err1["type"] == "ERROR"
            assert err1["payload"]["code"] == "INVALID_FRAME"

            # Invalid JSON
            s_bad.sendall(b"{broken-json\n")
            err2 = r_bad.recv_message(s_bad)
            assert err2["type"] == "ERROR"
            assert err2["payload"]["code"] == "INVALID_FRAME"

            # Unknown message type
            s_bad.sendall(b'{"type":"UNKNOWN_OP","payload":{}}\n')
            err3 = r_bad.recv_message(s_bad)
            assert err3["type"] == "ERROR"
            assert err3["payload"]["code"] == "INVALID_MESSAGE"

            # Good client works completely unaffected
            send_message(s_good, make_message(MessageType.JOIN, {"username": "Healthy"}))
            welcome = r_good.recv_message(s_good)
            assert welcome["type"] == "WELCOME"

            # Oversized frame triggers FRAME_TOO_LARGE and closes offending client
            s_bad.sendall(b'{"type":"JOIN","payload":{"username":"' + b"x" * 200 + b'"}}\n')
            err4 = r_bad.recv_message(s_bad)
            assert err4["type"] == "ERROR"
            assert err4["payload"]["code"] == "FRAME_TOO_LARGE"
            assert r_bad.recv_message(s_bad) is None


def test_client_leave_and_unexpected_disconnect_invoke_on_disconnect_once() -> None:
    disconnected: list[str] = []
    disc_lock = threading.Lock()

    def on_disconnect(conn: ClientConnection) -> None:
        with disc_lock:
            disconnected.append(conn.conn_id)

    with CardyServer(socket_timeout=0.05, on_disconnect=on_disconnect) as server:
        with raw_tcp_client(server.host, server.port) as (s1, r1):
            send_message(s1, make_message(MessageType.JOIN, {"username": "Leaver"}))
            assert r1.recv_message(s1)["type"] == "WELCOME"
            conn_id_1 = server.get_connection_by_player("player-1").conn_id

            # Explicit LEAVE closes connection and fires on_disconnect once
            send_message(s1, make_message(MessageType.LEAVE, {}))
            assert r1.recv_message(s1) is None
            assert wait_until(lambda: conn_id_1 in disconnected)
            assert server.connection_count == 0

        # Unexpected drop with incomplete frame
        s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s2.settimeout(3.0)
        s2.connect((server.host, server.port))
        assert wait_until(lambda: server.connection_count == 1)
        conn_id_2 = server.connections[0].conn_id
        s2.sendall(b'{"type":"JOIN"')  # incomplete frame then abrupt close
        s2.close()

        assert wait_until(lambda: conn_id_2 in disconnected)
        assert server.connection_count == 0
        assert disconnected.count(conn_id_1) == 1
        assert disconnected.count(conn_id_2) == 1


def test_stop_closes_active_client_connections_cleanly() -> None:
    server = CardyServer(socket_timeout=0.05)
    server.start()
    try:
        with (
            raw_tcp_client(server.host, server.port) as (s1, r1),
            raw_tcp_client(server.host, server.port) as (s2, r2),
        ):
            send_message(s1, make_message(MessageType.JOIN, {"username": "A"}))
            send_message(s2, make_message(MessageType.JOIN, {"username": "B"}))
            assert r1.recv_message(s1)["type"] == "WELCOME"
            assert r2.recv_message(s2)["type"] == "WELCOME"
            assert server.connection_count == 2

            server.stop(timeout=2.0)

            assert server.is_running is False
            assert server.connection_count == 0
            assert r1.recv_message(s1) is None
            assert r2.recv_message(s2) is None
    finally:
        server.stop()


def test_stop_joins_handler_thread_that_already_left_registry() -> None:
    """Regression test: stop() must not return while a handler thread is still alive.

    After a client LEAVE the handler thread removes its own connection from the
    registry and only then runs on_disconnect. stop() used to join just the
    threads of connections still in the registry, so it could return while
    that thread was still running.
    """
    entered_disconnect = threading.Event()
    release_disconnect = threading.Event()

    def _blocking_on_disconnect(_conn: ClientConnection) -> None:
        entered_disconnect.set()
        release_disconnect.wait(timeout=5.0)

    server = CardyServer(socket_timeout=0.05, on_disconnect=_blocking_on_disconnect)
    server.start()
    releaser = threading.Timer(0.3, release_disconnect.set)
    try:
        with raw_tcp_client(server.host, server.port) as (sock, reader):
            send_message(sock, make_message(MessageType.JOIN, {"username": "Alice"}))
            assert reader.recv_message(sock)["type"] == "WELCOME"
            handler_thread = server.connections[0].thread
            assert handler_thread is not None

            send_message(sock, make_message(MessageType.LEAVE, {}))
            assert entered_disconnect.wait(timeout=3.0)
            # The connection is gone from the registry, but its thread is
            # parked inside on_disconnect until the timer releases it.
            assert server.connection_count == 0
            assert handler_thread.is_alive()

            releaser.start()
            server.stop()
            assert not handler_thread.is_alive()
    finally:
        release_disconnect.set()
        releaser.cancel()
        server.stop()

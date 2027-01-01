"""Unit tests for unexpected client disconnect detection in CardyServer (Issue #26)."""

from __future__ import annotations

import socket
import struct
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from cardy.networking.server import CardyServer, ClientConnection
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message


@contextmanager
def raw_tcp_client(
    host: str, port: int, timeout: float = 3.0
) -> Iterator[tuple[socket.socket, FrameReader]]:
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


def _enable_rst_linger(sock: socket.socket) -> None:
    """Configure SO_LINGER(1, 0) so closing *sock* sends an immediate TCP RST."""
    fmt = "HH" if sys.platform == "win32" else "ii"
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(fmt, 1, 0))


class _SendFailingSocket:
    """Socket stand-in whose sendall raises an OSError while recv idles."""

    def __init__(self, exc: OSError) -> None:
        self._exc = exc
        self.closed = False

    def recv(self, _bufsize: int) -> bytes:
        if self.closed:
            return b""
        raise TimeoutError("simulated idle socket")

    def sendall(self, _data: bytes) -> None:
        raise self._exc

    def shutdown(self, _how: int) -> None:
        self.closed = True

    def close(self) -> None:
        self.closed = True


def test_abrupt_so_linger_rst_drop_detected_without_crashing_server() -> None:
    disconnected: list[tuple[str, str | None]] = []
    lock = threading.Lock()

    def on_disconnect(conn: ClientConnection) -> None:
        with lock:
            disconnected.append((conn.conn_id, conn.disconnect_reason))

    with CardyServer(socket_timeout=0.05, on_disconnect=on_disconnect) as server:
        with raw_tcp_client(server.host, server.port) as (s_good, r_good):
            send_message(s_good, make_message(MessageType.JOIN, {"username": "Healthy"}))
            assert r_good.recv_message(s_good)["type"] == "WELCOME"

            s_drop = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s_drop.settimeout(3.0)
            s_drop.connect((server.host, server.port))
            r_drop = FrameReader()
            send_message(s_drop, make_message(MessageType.JOIN, {"username": "RstDropper"}))
            assert r_drop.recv_message(s_drop)["type"] == "WELCOME"

            dropped_conn = server.get_connection_by_player("player-2")
            assert dropped_conn is not None
            dropped_conn_id = dropped_conn.conn_id
            assert server.connection_count == 2

            # Trigger an immediate TCP RST (WinError 10054 / ConnectionResetError)
            _enable_rst_linger(s_drop)
            s_drop.close()

            assert wait_until(lambda: len(disconnected) == 1)
            assert server.connection_count == 1
            assert server.is_running is True
            assert disconnected[0][0] == dropped_conn_id
            assert disconnected[0][1] is not None
            assert (
                disconnected[0][1].startswith("socket_error:")
                or disconnected[0][1] == "eof"
            )

            # Remaining client and new connections stay completely healthy
            assert server.send_to_player(
                "player-1", MessageType.STATE_UPDATE, {"status": "alive"}
            )
            msg = r_good.recv_message(s_good)
            assert msg == {"type": "STATE_UPDATE", "payload": {"status": "alive"}}

            with raw_tcp_client(server.host, server.port) as (s_new, r_new):
                send_message(s_new, make_message(MessageType.JOIN, {"username": "NewJoiner"}))
                welcome_new = r_new.recv_message(s_new)
                assert welcome_new is not None and welcome_new["type"] == "WELCOME"
                assert server.connection_count == 2


def test_clean_close_and_partial_frame_eof_detected_cleanly() -> None:
    disconnected: list[tuple[str, str | None]] = []
    lock = threading.Lock()

    def on_disconnect(conn: ClientConnection) -> None:
        with lock:
            disconnected.append((conn.conn_id, conn.disconnect_reason))

    with CardyServer(socket_timeout=0.05, on_disconnect=on_disconnect) as server:
        with raw_tcp_client(server.host, server.port) as (s_good, r_good):
            send_message(s_good, make_message(MessageType.JOIN, {"username": "Survivor"}))
            assert r_good.recv_message(s_good)["type"] == "WELCOME"

            # 1. Clean socket close (window closed cleanly -> EOF b"")
            s_clean = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s_clean.settimeout(3.0)
            s_clean.connect((server.host, server.port))
            r_clean = FrameReader()
            send_message(s_clean, make_message(MessageType.JOIN, {"username": "CleanClose"}))
            assert r_clean.recv_message(s_clean)["type"] == "WELCOME"
            clean_conn = server.get_connection_by_player("player-2")
            assert clean_conn is not None
            clean_id = clean_conn.conn_id
            s_clean.close()

            assert wait_until(lambda: len(disconnected) == 1)
            assert disconnected[0] == (clean_id, "eof")
            assert server.connection_count == 1
            assert server.is_running is True

            # 2. Partial/incomplete frame followed by close (MalformedFrameError Unexpected EOF)
            s_partial = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s_partial.settimeout(3.0)
            s_partial.connect((server.host, server.port))
            assert wait_until(lambda: server.connection_count == 2)
            partial_id = [c.conn_id for c in server.connections if c.player_id is None][0]
            s_partial.sendall(b'{"type":"PLAY_')
            s_partial.close()

            assert wait_until(lambda: len(disconnected) == 2)
            assert disconnected[1] == (partial_id, "unexpected_eof")
            assert server.connection_count == 1
            assert server.is_running is True

            # Healthy client remains unaffected
            assert server.send_to_player("player-1", MessageType.LOBBY_UPDATE, {"ok": True})
            assert r_good.recv_message(s_good) == {
                "type": "LOBBY_UPDATE",
                "payload": {"ok": True},
            }


@pytest.mark.parametrize(
    "send_exc",
    [
        BrokenPipeError("broken pipe"),
        ConnectionResetError(10054, "connection reset by peer"),
        ConnectionAbortedError(10053, "software caused connection abort"),
        OSError("generic write failure"),
    ],
)
def test_dead_socket_detected_during_send_and_broadcast_fires_disconnect_once(
    send_exc: OSError,
) -> None:
    disconnected: list[tuple[str, str | None]] = []
    lock = threading.Lock()

    def on_disconnect(conn: ClientConnection) -> None:
        with lock:
            disconnected.append((conn.conn_id, conn.disconnect_reason))
        # Verify calling send_to_connection / broadcast inside on_disconnect does not recurse or deadlock
        server.send_to_connection(conn.conn_id, MessageType.ERROR, {"code": "X", "message": "x"})

    with CardyServer(socket_timeout=0.05, on_disconnect=on_disconnect) as server:
        with (
            raw_tcp_client(server.host, server.port) as (s1, r1),
            raw_tcp_client(server.host, server.port) as (s2, r2),
            raw_tcp_client(server.host, server.port) as (s3, r3),
        ):
            send_message(s1, make_message(MessageType.JOIN, {"username": "Alice"}))
            w1 = r1.recv_message(s1)
            assert w1 is not None and w1["type"] == "WELCOME"
            send_message(s2, make_message(MessageType.JOIN, {"username": "DeadBob"}))
            w2 = r2.recv_message(s2)
            assert w2 is not None and w2["type"] == "WELCOME"
            send_message(s3, make_message(MessageType.JOIN, {"username": "Carol"}))
            w3 = r3.recv_message(s3)
            assert w3 is not None and w3["type"] == "WELCOME"

            dead_conn = server.get_connection_by_player(w2["payload"]["player_id"])
            assert dead_conn is not None
            dead_conn_id = dead_conn.conn_id

            # Swap underlying socket to simulate dead write channel before reader sees EOF
            with dead_conn._send_lock:
                real_sock = dead_conn.sock
                dead_conn.sock = _SendFailingSocket(send_exc)  # type: ignore[assignment]

            try:
                # broadcast_raw delivers to Alice & Carol and cleans up DeadBob outside _lock
                sent = server.broadcast_raw(
                    MessageType.STATE_UPDATE,
                    {"round": 1},
                    joined_only=True,
                )
                assert sent == 2
                assert r1.recv_message(s1) == {
                    "type": "STATE_UPDATE",
                    "payload": {"round": 1},
                }
                assert r3.recv_message(s3) == {
                    "type": "STATE_UPDATE",
                    "payload": {"round": 1},
                }

                assert wait_until(lambda: len(disconnected) == 1)
                # Give _client_loop time to notice dead_conn.closed and exit its finally block
                time.sleep(0.1)
                assert len(disconnected) == 1
                assert disconnected[0] == (dead_conn_id, f"send_error:{type(send_exc).__name__}")
                assert server.connection_count == 2
                assert server.get_connection(dead_conn_id) is None
                assert server.is_running is True
            finally:
                try:
                    real_sock.close()
                except OSError:
                    pass


def test_dead_socket_detected_in_broadcast_per_connection_and_send_to_connection() -> None:
    disconnected: list[str] = []
    lock = threading.Lock()

    def on_disconnect(conn: ClientConnection) -> None:
        with lock:
            disconnected.append(conn.conn_id)

    with CardyServer(socket_timeout=0.05, on_disconnect=on_disconnect) as server:
        with (
            raw_tcp_client(server.host, server.port) as (s1, r1),
            raw_tcp_client(server.host, server.port) as (s2, r2),
            raw_tcp_client(server.host, server.port) as (s3, r3),
        ):
            send_message(s1, make_message(MessageType.JOIN, {"username": "P1"}))
            w1 = r1.recv_message(s1)
            assert w1 is not None and w1["type"] == "WELCOME"
            send_message(s2, make_message(MessageType.JOIN, {"username": "P2"}))
            w2 = r2.recv_message(s2)
            assert w2 is not None and w2["type"] == "WELCOME"
            send_message(s3, make_message(MessageType.JOIN, {"username": "P3"}))
            w3 = r3.recv_message(s3)
            assert w3 is not None and w3["type"] == "WELCOME"

            c2 = server.get_connection_by_player(w2["payload"]["player_id"])
            c3 = server.get_connection_by_player(w3["payload"]["player_id"])
            assert c2 is not None and c3 is not None

            with c2._send_lock:
                real_s2 = c2.sock
                c2.sock = _SendFailingSocket(ConnectionResetError("dead p2"))  # type: ignore[assignment]
            with c3._send_lock:
                real_s3 = c3.sock
                c3.sock = _SendFailingSocket(BrokenPipeError("dead p3"))  # type: ignore[assignment]

            try:
                # 1. send_to_connection failure on P2 triggers disconnect once
                assert server.send_to_connection(c2.conn_id, MessageType.STATE_UPDATE, {"n": 1}) is False
                assert disconnected == [c2.conn_id]
                assert server.connection_count == 2

                # 2. broadcast_per_connection delivers to P1 and disconnects dead P3 after loop
                sent = server.broadcast_per_connection(
                    lambda conn: (MessageType.STATE_UPDATE, {"you": conn.username}),
                    joined_only=True,
                )
                assert sent == 1
                assert r1.recv_message(s1) == {
                    "type": "STATE_UPDATE",
                    "payload": {"you": "P1"},
                }
                assert disconnected == [c2.conn_id, c3.conn_id]
                assert server.connection_count == 1
                assert server.is_running is True
            finally:
                for sock in (real_s2, real_s3):
                    try:
                        sock.close()
                    except OSError:
                        pass


def test_faulty_on_disconnect_callback_never_crashes_server_or_accept_loop() -> None:
    calls: list[str] = []
    lock = threading.Lock()

    def exploding_on_disconnect(conn: ClientConnection) -> None:
        with lock:
            calls.append(conn.conn_id)
        raise RuntimeError(f"callback explosion for {conn.conn_id}")

    with CardyServer(socket_timeout=0.05, on_disconnect=exploding_on_disconnect) as server:
        with raw_tcp_client(server.host, server.port) as (s_good, r_good):
            send_message(s_good, make_message(MessageType.JOIN, {"username": "Healthy"}))
            assert r_good.recv_message(s_good)["type"] == "WELCOME"

            # 1. Drop via RST while on_disconnect raises RuntimeError
            s_drop = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s_drop.settimeout(3.0)
            s_drop.connect((server.host, server.port))
            r_drop = FrameReader()
            send_message(s_drop, make_message(MessageType.JOIN, {"username": "Dropper"}))
            assert r_drop.recv_message(s_drop)["type"] == "WELCOME"
            _enable_rst_linger(s_drop)
            s_drop.close()

            assert wait_until(lambda: len(calls) == 1)
            assert server.is_running is True
            assert server.connection_count == 1

            # 2. Drop via failed send while on_disconnect raises RuntimeError
            with raw_tcp_client(server.host, server.port) as (s_send_fail, r_send_fail):
                send_message(s_send_fail, make_message(MessageType.JOIN, {"username": "SendFail"}))
                assert r_send_fail.recv_message(s_send_fail)["type"] == "WELCOME"
                c_fail = server.get_connection_by_player("player-3")
                assert c_fail is not None
                with c_fail._send_lock:
                    real_fail_sock = c_fail.sock
                    c_fail.sock = _SendFailingSocket(BrokenPipeError("broken"))  # type: ignore[assignment]
                try:
                    assert server.send_to_connection(c_fail.conn_id, MessageType.LOBBY_UPDATE, {}) is False
                finally:
                    try:
                        real_fail_sock.close()
                    except OSError:
                        pass

            assert len(calls) == 2
            assert server.is_running is True
            assert server.connection_count == 1

            # 3. Accept loop & existing client continue operating normally
            assert server.send_to_player("player-1", MessageType.STATE_UPDATE, {"ok": 1})
            assert r_good.recv_message(s_good) == {
                "type": "STATE_UPDATE",
                "payload": {"ok": 1},
            }
            with raw_tcp_client(server.host, server.port) as (s_new, r_new):
                send_message(s_new, make_message(MessageType.JOIN, {"username": "AfterFault"}))
                assert r_new.recv_message(s_new)["type"] == "WELCOME"
                assert server.connection_count == 2


def test_multiple_simultaneous_abrupt_drops_fire_disconnect_once_each() -> None:
    disconnected: list[str] = []
    disc_lock = threading.Lock()
    echoed: list[str] = []
    echo_lock = threading.Lock()

    def on_disconnect(conn: ClientConnection) -> None:
        with disc_lock:
            disconnected.append(conn.conn_id)

    with CardyServer(socket_timeout=0.05, on_disconnect=on_disconnect) as server:
        def on_play(conn: ClientConnection, msg: WireMessage) -> None:
            with echo_lock:
                echoed.append(f"{conn.username}:{msg.payload['payload']['card_id']}")
            server.send_to_connection(
                conn.conn_id,
                MessageType.STATE_UPDATE,
                {"played": msg.payload["payload"]["card_id"]},
            )

        server.register_handler(MessageType.ACTION, on_play)

        with (
            raw_tcp_client(server.host, server.port) as (s_keep_1, r_keep_1),
            raw_tcp_client(server.host, server.port) as (s_keep_2, r_keep_2),
        ):
            send_message(s_keep_1, make_message(MessageType.JOIN, {"username": "Keep1"}))
            send_message(s_keep_2, make_message(MessageType.JOIN, {"username": "Keep2"}))
            assert r_keep_1.recv_message(s_keep_1)["type"] == "WELCOME"
            assert r_keep_2.recv_message(s_keep_2)["type"] == "WELCOME"

            drop_count = 6
            drop_sockets: list[socket.socket] = []
            dropped_conn_ids: list[str] = []
            for idx in range(drop_count):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(3.0)
                sock.connect((server.host, server.port))
                reader = FrameReader()
                send_message(sock, make_message(MessageType.JOIN, {"username": f"Drop{idx}"}))
                welcome = reader.recv_message(sock)
                assert welcome is not None and welcome["type"] == "WELCOME"
                conn = server.get_connection_by_player(welcome["payload"]["player_id"])
                assert conn is not None
                dropped_conn_ids.append(conn.conn_id)
                drop_sockets.append(sock)

            assert server.connection_count == 2 + drop_count

            barrier = threading.Barrier(drop_count)
            errors: list[BaseException] = []

            def drop_worker(idx: int, sock: socket.socket) -> None:
                try:
                    barrier.wait(timeout=3.0)
                    if idx % 3 == 0:
                        _enable_rst_linger(sock)
                        sock.close()
                    elif idx % 3 == 1:
                        sock.sendall(b'{"type":"PLAY_')
                        sock.close()
                    else:
                        sock.close()
                except BaseException as exc:  # pragma: no cover - diagnostic capture
                    errors.append(exc)

            threads = [
                threading.Thread(target=drop_worker, args=(i, drop_sockets[i]))
                for i in range(drop_count)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            assert not errors
            assert wait_until(lambda: len(disconnected) == drop_count)
            # Allow any in-flight threads to settle, then verify no duplicate callbacks
            time.sleep(0.1)
            assert len(disconnected) == drop_count
            assert set(disconnected) == set(dropped_conn_ids)
            assert server.connection_count == 2
            assert server.is_running is True

            # Remaining clients keep working cleanly
            send_message(s_keep_1, make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_id": "c1"}}))
            send_message(s_keep_2, make_message(MessageType.ACTION, {"action_type": "play", "payload": {"card_id": "c2"}}))
            assert r_keep_1.recv_message(s_keep_1) == {
                "type": "STATE_UPDATE",
                "payload": {"played": "c1"},
            }
            assert r_keep_2.recv_message(s_keep_2) == {
                "type": "STATE_UPDATE",
                "payload": {"played": "c2"},
            }
            assert set(echoed) == {"Keep1:c1", "Keep2:c2"}


def test_accept_loop_survives_transient_connection_reset_on_accept() -> None:
    server = CardyServer(socket_timeout=0.05)
    server.start()
    try:
        with server._lock:
            real_listen = server._listen_sock
        assert real_listen is not None

        raised_once = threading.Event()

        class _TransientAcceptSocket:
            def accept(self) -> tuple[socket.socket, Any]:
                if not raised_once.is_set():
                    raised_once.set()
                    raise ConnectionResetError(10054, "client aborted before accept")
                return real_listen.accept()

            def close(self) -> None:
                real_listen.close()

        with server._lock:
            server._listen_sock = _TransientAcceptSocket()  # type: ignore[assignment]

        assert raised_once.wait(timeout=2.0)
        time.sleep(0.05)
        assert server.is_running is True

        # Real client still connects and completes JOIN after transient accept() error
        with raw_tcp_client(server.host, server.port) as (sock, reader):
            send_message(sock, make_message(MessageType.JOIN, {"username": "PostTransient"}))
            welcome = reader.recv_message(sock)
            assert welcome is not None and welcome["type"] == "WELCOME"
            assert welcome["payload"]["username"] == "PostTransient"
    finally:
        server.stop()

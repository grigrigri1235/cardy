"""Unit tests for the CardyClient TCP networking layer."""

from __future__ import annotations

import socket
import threading
import time
from typing import Any

import pytest

from cardy.networking.client import (
    CardyClient,
    ClientError,
    ClientValidationError,
    ConnectionClosedError,
)
from cardy.protocol.framing import FrameReader, encode_frame, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message


class _MockServer:
    """Lightweight single/multi-client TCP mock server for client unit tests."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(4)
        self._listener.settimeout(0.2)
        self.host, self.port = self._listener.getsockname()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn.settimeout(5.0)
            thread = threading.Thread(target=self._run_client, args=(conn,), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _run_client(self, conn: socket.socket) -> None:
        try:
            self._handler(conn)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        self._accept_thread.join(timeout=2.0)
        for thread in self._threads:
            thread.join(timeout=2.0)

    def __enter__(self) -> _MockServer:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


def test_validation_rejects_invalid_connection_arguments() -> None:
    client = CardyClient()

    with pytest.raises(ClientValidationError):
        client.connect("", 9000, "alice")
    with pytest.raises(ClientValidationError):
        client.connect("   ", 9000, "alice")
    with pytest.raises(ClientValidationError):
        client.connect(None, 9000, "alice")  # type: ignore[arg-type]

    for bad_port in (0, -1, 65536, True, "9000"):
        with pytest.raises(ClientValidationError):
            client.connect("127.0.0.1", bad_port, "alice")  # type: ignore[arg-type]

    for bad_username in ("", "   ", 123):
        with pytest.raises(ClientValidationError):
            client.connect("127.0.0.1", 9000, bad_username)  # type: ignore[arg-type]

    for bad_timeout in (0, -1.5, False, "5"):
        with pytest.raises(ClientValidationError):
            client.connect("127.0.0.1", 9000, "alice", timeout=bad_timeout)  # type: ignore[arg-type]

    with pytest.raises(ClientValidationError):
        client.connect("127.0.0.1", 9000, "alice", host_token=123)  # type: ignore[arg-type]

    with pytest.raises(ClientValidationError):
        CardyClient(max_frame_bytes=0)


def test_connect_handshake_and_host_token() -> None:
    observed_joins: list[dict[str, Any]] = []
    server_done = threading.Event()

    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        raw = reader.recv_message(conn)
        assert raw is not None
        observed_joins.append(raw)
        is_host = raw["payload"].get("host_token") == "secret-host"
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {
                    "player_id": "p-1" if is_host else "p-2",
                    "username": raw["payload"]["username"],
                    "is_host": is_host,
                },
            ),
        )
        # Wait until client sends LEAVE
        leave = reader.recv_message(conn)
        assert leave == {"type": "LEAVE", "payload": {}}
        server_done.set()

    with _MockServer(handler) as server:
        with CardyClient() as client:
            welcome = client.connect(
                f" {server.host} ",
                server.port,
                " Alice ",
                host_token="secret-host",
            )
            assert welcome.type is MessageType.WELCOME
            assert client.is_connected is True
            assert client.host == server.host
            assert client.port == server.port
            assert client.player_id == "p-1"
            assert client.username == "Alice"
            assert client.is_host is True

        assert server_done.wait(timeout=2.0)
        assert observed_joins == [
            {"type": "JOIN", "payload": {"username": "Alice", "host_token": "secret-host"}}
        ]

        # Regular player without host_token omits host_token from JOIN payload
        server_done.clear()
        with CardyClient() as guest:
            guest.connect(server.host, server.port, "Bob")
            assert guest.player_id == "p-2"
            assert guest.username == "Bob"
            assert guest.is_host is False

        assert server_done.wait(timeout=2.0)
        assert observed_joins[1] == {"type": "JOIN", "payload": {"username": "Bob"}}


def test_coalesced_welcome_and_lobby_update_are_both_delivered() -> None:
    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        coalesced = encode_frame(
            make_message(
                MessageType.WELCOME,
                {"player_id": "p-1", "username": "Alice", "is_host": True},
            )
        ) + encode_frame(
            make_message(
                MessageType.LOBBY_UPDATE,
                {
                    "phase": "LOBBY",
                    "host_id": "p-1",
                    "players": [{"player_id": "p-1", "username": "Alice", "is_host": True}],
                    "min_players": 2,
                    "max_players": 4,
                },
            )
        )
        conn.sendall(coalesced)
        reader.recv_message(conn)

    with _MockServer(handler) as server, CardyClient() as client:
        client.connect(server.host, server.port, "Alice")
        lobby_msg = client.receive(timeout=2.0)
        assert lobby_msg is not None
        assert lobby_msg.type is MessageType.LOBBY_UPDATE
        assert lobby_msg.payload["host_id"] == "p-1"


def test_join_error_response_raises_client_error_and_closes_socket() -> None:
    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        send_message(
            conn,
            make_message(
                MessageType.ERROR,
                {"code": "INVALID_HOST_TOKEN", "message": "Invalid host token."},
            ),
        )

    with _MockServer(handler) as server:
        client = CardyClient()
        with pytest.raises(ClientError, match="Invalid host token") as exc_info:
            client.connect(server.host, server.port, "Alice", host_token="wrong")
        assert exc_info.value.code == "INVALID_HOST_TOKEN"
        assert client.is_connected is False


def test_handshake_eof_raises_connection_closed_error() -> None:
    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        reader.recv_message(conn)
        # Close immediately without WELCOME

    with _MockServer(handler) as server:
        client = CardyClient()
        with pytest.raises(ConnectionClosedError, match="closed connection during handshake"):
            client.connect(server.host, server.port, "Alice")
        assert client.is_connected is False


def test_handshake_unexpected_or_invalid_welcome_raises_client_error() -> None:
    def handler_wrong_type(conn: socket.socket) -> None:
        reader = FrameReader()
        reader.recv_message(conn)
        send_message(conn, make_message(MessageType.LOBBY_UPDATE, {}))

    with _MockServer(handler_wrong_type) as server:
        client = CardyClient()
        with pytest.raises(ClientError) as exc_info:
            client.connect(server.host, server.port, "Alice")
        assert exc_info.value.code == "UNEXPECTED_HANDSHAKE_RESPONSE"

    def handler_bad_payload(conn: socket.socket) -> None:
        reader = FrameReader()
        reader.recv_message(conn)
        send_message(conn, make_message(MessageType.WELCOME, {"username": "Alice", "is_host": True}))

    with _MockServer(handler_bad_payload) as server:
        client = CardyClient()
        with pytest.raises(ClientError) as exc_info:
            client.connect(server.host, server.port, "Alice")
        assert exc_info.value.code == "INVALID_WELCOME"


def test_handshake_timeout_and_connection_failure() -> None:
    def slow_handler(conn: socket.socket) -> None:
        reader = FrameReader()
        reader.recv_message(conn)
        time.sleep(0.5)

    with _MockServer(slow_handler) as server:
        client = CardyClient()
        with pytest.raises(ClientError) as exc_info:
            client.connect(server.host, server.port, "Alice", timeout=0.08)
        assert exc_info.value.code == "TIMEOUT"
        assert client.is_connected is False

    # Closed port -> CONNECTION_FAILED
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    closed_port = probe.getsockname()[1]
    probe.close()

    client2 = CardyClient()
    with pytest.raises(ClientError) as exc_info2:
        client2.connect("127.0.0.1", closed_port, "Alice", timeout=5.0)
    assert exc_info2.value.code == "CONNECTION_FAILED"


def test_send_commands_and_background_queue_and_callbacks() -> None:
    received_on_server: list[dict[str, Any]] = []
    server_ready_for_disconnect = threading.Event()

    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {"player_id": "p-1", "username": "Alice", "is_host": True},
            ),
        )
        while True:
            msg = reader.recv_message(conn)
            if msg is None:
                break
            received_on_server.append(msg)
            if msg["type"] == "START_GAME":
                send_message(
                    conn,
                    make_message(
                        MessageType.STATE_UPDATE,
                        {"phase": "PLAYING", "active_player_id": "p-1"},
                    ),
                )
            elif msg["type"] == "PLAY_CARD":
                send_message(
                    conn,
                    make_message(
                        MessageType.ERROR,
                        {"code": "OUT_OF_TURN", "message": "Not your turn."},
                    ),
                )
            elif msg["type"] == "LEAVE":
                break
        server_ready_for_disconnect.set()

    callback_messages: list[WireMessage] = []
    callback_event = threading.Event()
    disconnects: list[Exception | None] = []

    def on_message(msg: WireMessage) -> None:
        callback_messages.append(msg)
        if len(callback_messages) >= 2:
            callback_event.set()
        if len(callback_messages) == 1:
            # Verify exceptions in user callbacks do not crash the receiver thread
            raise RuntimeError("callback boom")

    with _MockServer(handler) as server:
        client = CardyClient(
            on_message=on_message,
            on_disconnect=lambda exc: disconnects.append(exc),
        )
        with pytest.raises(ConnectionClosedError):
            client.send_start_game()

        client.connect(server.host, server.port, "Alice")

        with pytest.raises(ClientError) as already_exc:
            client.connect(server.host, server.port, "Alice")
        assert already_exc.value.code == "ALREADY_CONNECTED"

        assert client.receive(timeout=0) is None
        with pytest.raises(ClientValidationError):
            client.receive(timeout=-1)
        with pytest.raises(ClientValidationError):
            client.send_play_card("   ")

        client.send_start_game()
        client.send_play_card("c-42")

        assert callback_event.wait(timeout=2.0)
        m1 = client.receive(timeout=2.0)
        m2 = client.receive(timeout=2.0)
        assert m1 is not None and m1.type is MessageType.STATE_UPDATE
        assert m2 is not None and m2.type is MessageType.ERROR
        assert m2.payload["code"] == "OUT_OF_TURN"
        assert client.poll_messages() == []
        assert [m.type for m in callback_messages] == [
            MessageType.STATE_UPDATE,
            MessageType.ERROR,
        ]

        client.close()
        client.close()  # idempotent
        assert client.is_connected is False
        assert server_ready_for_disconnect.wait(timeout=2.0)
        assert disconnects == []  # explicit close should not trigger unexpected disconnect callback
        assert [m["type"] for m in received_on_server] == ["START_GAME", "PLAY_CARD", "LEAVE"]


def test_poll_messages_drains_all_queued_messages() -> None:
    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {"player_id": "p-1", "username": "Alice", "is_host": True},
            ),
        )
        send_message(conn, make_message(MessageType.LOBBY_UPDATE, {"phase": "LOBBY"}))
        send_message(conn, make_message(MessageType.GAME_OVER, {"phase": "FINISHED", "reason": "win"}))
        reader.recv_message(conn)

    with _MockServer(handler) as server, CardyClient() as client:
        client.connect(server.host, server.port, "Alice")
        deadline = time.monotonic() + 2.0
        collected: list[WireMessage] = []
        while len(collected) < 2 and time.monotonic() < deadline:
            collected.extend(client.poll_messages())
            time.sleep(0.01)

        assert [m.type for m in collected] == [
            MessageType.LOBBY_UPDATE,
            MessageType.GAME_OVER,
        ]
        assert client.poll_messages() == []


def test_unexpected_server_drop_updates_state_and_invokes_disconnect_callback() -> None:
    drop_now = threading.Event()

    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {"player_id": "p-1", "username": "Alice", "is_host": True},
            ),
        )
        drop_now.wait(timeout=2.0)
        # Drop connection without warning

    disconnect_events: list[Exception | None] = []
    disconnect_signal = threading.Event()

    def on_disconnect(exc: Exception | None) -> None:
        disconnect_events.append(exc)
        disconnect_signal.set()

    with _MockServer(handler) as server:
        client = CardyClient(on_disconnect=on_disconnect)
        client.connect(server.host, server.port, "Alice")
        assert client.is_connected is True

        # Start blocking receive(timeout=None) and ensure drop unblocks it
        received_box: list[WireMessage | None] = []

        def wait_receive() -> None:
            received_box.append(client.receive(timeout=None))

        waiter = threading.Thread(target=wait_receive, daemon=True)
        waiter.start()
        time.sleep(0.05)

        drop_now.set()
        assert disconnect_signal.wait(timeout=2.0)
        waiter.join(timeout=2.0)

        assert not waiter.is_alive()
        assert received_box == [None]
        assert client.is_connected is False
        assert len(disconnect_events) == 1
        assert isinstance(disconnect_events[0], ConnectionClosedError)

        with pytest.raises(ConnectionClosedError):
            client.send_start_game()

        client.close()


def test_malformed_server_frame_triggers_protocol_disconnect() -> None:
    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {"player_id": "p-1", "username": "Alice", "is_host": False},
            ),
        )
        conn.sendall(b"{not valid json\n")

    disconnect_events: list[Exception | None] = []
    disconnect_signal = threading.Event()

    def on_disconnect(exc: Exception | None) -> None:
        disconnect_events.append(exc)
        disconnect_signal.set()

    with _MockServer(handler) as server, CardyClient(on_disconnect=on_disconnect) as client:
        client.connect(server.host, server.port, "Alice")
        assert disconnect_signal.wait(timeout=2.0)
        assert client.is_connected is False
        assert len(disconnect_events) == 1
        assert isinstance(disconnect_events[0], ClientError)
        assert disconnect_events[0].code == "PROTOCOL_ERROR"


def test_reconnect_after_close_succeeds() -> None:
    counter = 0

    def handler(conn: socket.socket) -> None:
        nonlocal counter
        reader = FrameReader()
        raw = reader.recv_message(conn)
        assert raw is not None
        counter += 1
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {
                    "player_id": f"p-{counter}",
                    "username": raw["payload"]["username"],
                    "is_host": counter == 1,
                },
            ),
        )
        reader.recv_message(conn)

    with _MockServer(handler) as server:
        client = CardyClient()
        client.connect(server.host, server.port, "Alice")
        assert client.player_id == "p-1"
        client.close()

        client.connect(server.host, server.port, "Alice2")
        assert client.is_connected is True
        assert client.player_id == "p-2"
        assert client.username == "Alice2"
        assert client.is_host is False
        client.close()


def test_client_close_joins_recv_thread_on_concurrent_server_stop() -> None:
    """Regression test: client.close() must not return while cardy-client-* is still alive."""
    from cardy.networking.server import CardyServer

    def _alive_client_threads() -> list[threading.Thread]:
        # Only the client's own receiver thread ("cardy-client-<player_id>").
        # The server's handler threads ("cardy-client-conn-<n>") belong to
        # server.stop(), which may still be running in the even trials below.
        return [
            t
            for t in threading.enumerate()
            if t.is_alive()
            and t.name.startswith("cardy-client-")
            and not t.name.startswith("cardy-client-conn-")
        ]

    for trial in range(20):
        entered_disconnect = threading.Event()
        with CardyServer(socket_timeout=0.05) as server:
            def _on_disconnect(_exc: Exception | None) -> None:
                entered_disconnect.set()
                time.sleep(0.02)

            client = CardyClient(on_disconnect=_on_disconnect)
            client.connect(server.host, server.port, f"Alice{trial}")

            if trial % 2 == 0:
                # Race server.stop() and client.close() concurrently on a barrier
                barrier = threading.Barrier(2)
                stop_errors: list[BaseException] = []

                def _stop_server() -> None:
                    try:
                        barrier.wait(timeout=3.0)
                        server.stop()
                    except BaseException as exc:  # pragma: no cover
                        stop_errors.append(exc)

                stopper = threading.Thread(target=_stop_server)
                stopper.start()
                barrier.wait(timeout=3.0)
                client.close()
                assert _alive_client_threads() == [], (
                    f"Trial {trial}: cardy-client-* thread still alive after close()"
                )
                stopper.join(timeout=3.0)
                assert stop_errors == []
                # Once server.stop() has returned, its handler threads must be gone too.
                assert not [
                    t
                    for t in threading.enumerate()
                    if t.is_alive() and t.name.startswith("cardy-client-conn-")
                ], f"Trial {trial}: cardy-client-conn-* thread still alive after server.stop()"
            else:
                # Stop server first and call client.close() while _recv_loop is inside on_disconnect
                server.stop()
                assert entered_disconnect.wait(timeout=2.0)
                client.close()
                assert _alive_client_threads() == [], (
                    f"Trial {trial}: cardy-client-* thread still alive after close()"
                )


def test_client_close_inside_on_disconnect_does_not_deadlock() -> None:
    """Calling client.close() from inside on_disconnect must return without self-join error."""
    from cardy.networking.server import CardyServer

    callback_done = threading.Event()
    callback_errors: list[BaseException] = []
    client_box: list[CardyClient] = []

    def _on_disconnect(_exc: Exception | None) -> None:
        try:
            client_box[0].close()
        except BaseException as exc:  # pragma: no cover
            callback_errors.append(exc)
        finally:
            callback_done.set()

    with CardyServer(socket_timeout=0.05) as server:
        client = CardyClient(on_disconnect=_on_disconnect)
        client_box.append(client)
        client.connect(server.host, server.port, "Alice")
        server.stop()
        assert callback_done.wait(timeout=3.0)
        assert callback_errors == []

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not any(t.is_alive() and t.name.startswith("cardy-client-") for t in threading.enumerate()):
            break
        time.sleep(0.01)
    assert not any(t.is_alive() and t.name.startswith("cardy-client-") for t in threading.enumerate())


def test_send_action_play_and_pass_helpers_build_wire_payloads() -> None:
    received_on_server: list[dict[str, Any]] = []
    done = threading.Event()

    def handler(conn: socket.socket) -> None:
        reader = FrameReader()
        assert reader.recv_message(conn) is not None
        send_message(
            conn,
            make_message(
                MessageType.WELCOME,
                {"player_id": "p-1", "username": "Alice", "is_host": True},
            ),
        )
        while True:
            msg = reader.recv_message(conn)
            if msg is None:
                break
            received_on_server.append(msg)
            if len(received_on_server) >= 5:
                break
        done.set()

    with _MockServer(handler) as server:
        client = CardyClient()
        client.connect(server.host, server.port, "Alice")

        for bad_type in ("", "   ", None, 5):
            with pytest.raises(ClientValidationError):
                client.send_action(bad_type)  # type: ignore[arg-type]
        with pytest.raises(ClientValidationError):
            client.send_action("play", ["a1"])  # type: ignore[arg-type]
        for bad_ids in ([], "a1", ["a1", "a1"], ["a1", ""], ["a1", "  "], [1], None):
            with pytest.raises(ClientValidationError):
                client.send_play(bad_ids)  # type: ignore[arg-type]

        client.send_play(["a1", "a2"])
        client.send_pass()
        client.send_action("pass")
        client.send_action("foo", {"x": [1, {"y": 2}]})
        client.send_play_card("c-1")

        assert done.wait(timeout=2.0)
        assert [m["type"] for m in received_on_server] == ["ACTION"] * 4 + ["PLAY_CARD"]
        assert received_on_server[0]["payload"] == {
            "action_type": "play",
            "payload": {"card_ids": ["a1", "a2"]},
        }
        assert received_on_server[1]["payload"] == {"action_type": "pass", "payload": {}}
        assert received_on_server[2]["payload"] == {"action_type": "pass", "payload": {}}
        assert received_on_server[3] == {
            "type": "ACTION",
            "payload": {"action_type": "foo", "payload": {"x": [1, {"y": 2}]}},
        }
        assert received_on_server[4]["payload"] == {"card_id": "c-1"}
        client.close()

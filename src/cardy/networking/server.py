"""Local multi-client TCP server for cardy."""

from __future__ import annotations

import logging
import socket
import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from cardy.contracts.errors import EngineError
from cardy.protocol.framing import (
    DEFAULT_MAX_FRAME_BYTES,
    FrameReader,
    FrameTooLargeError,
    MalformedFrameError,
    send_message,
)
from cardy.protocol.messages import (
    MessageType,
    ProtocolMessageError,
    WireMessage,
    make_message,
    parse_message,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """Configuration for ``CardyServer``."""

    host: str = "127.0.0.1"
    port: int = 0
    backlog: int = 16
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES
    socket_timeout: float = 0.25
    host_token: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.host, str) or not self.host.strip():
            raise ValueError("ServerConfig.host must be a non-empty string.")
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise ValueError("ServerConfig.port must be an integer.")
        if not (0 <= self.port <= 65535):
            raise ValueError(f"ServerConfig.port must be between 0 and 65535, got {self.port}.")
        if isinstance(self.backlog, bool) or not isinstance(self.backlog, int) or self.backlog < 1:
            raise ValueError("ServerConfig.backlog must be an integer >= 1.")
        if (
            isinstance(self.max_frame_bytes, bool)
            or not isinstance(self.max_frame_bytes, int)
            or self.max_frame_bytes <= 0
        ):
            raise ValueError("ServerConfig.max_frame_bytes must be a positive integer.")
        if isinstance(self.socket_timeout, bool) or not isinstance(
            self.socket_timeout, (int, float)
        ) or self.socket_timeout <= 0:
            raise ValueError("ServerConfig.socket_timeout must be a positive number.")
        if self.host_token is not None and (
            not isinstance(self.host_token, str) or not self.host_token
        ):
            raise ValueError("ServerConfig.host_token must be a non-empty string or None.")


@dataclass(slots=True)
class ClientConnection:
    """Tracked state for a single connected TCP client."""

    conn_id: str
    sock: socket.socket
    addr: tuple[str, int]
    player_id: str | None = None
    username: str | None = None
    is_host: bool = False
    joined: bool = False
    reader: FrameReader = field(default_factory=FrameReader, repr=False)
    thread: threading.Thread | None = field(default=None, repr=False)
    closed: bool = False
    disconnect_reason: str | None = None
    _send_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def close_socket(self) -> None:
        """Idempotently shut down and close the underlying TCP socket."""
        with self._send_lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


MessageHandler = Callable[[ClientConnection, WireMessage], None]
DisconnectHandler = Callable[[ClientConnection], None]


class CardyServer:
    """Multi-client TCP server running locally on the host's machine."""

    def __init__(
        self,
        config: ServerConfig | None = None,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        backlog: int = 16,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        socket_timeout: float = 0.25,
        host_token: str | None = None,
        on_message: MessageHandler | None = None,
        on_disconnect: DisconnectHandler | None = None,
    ) -> None:
        if config is not None:
            self._config = config
        else:
            self._config = ServerConfig(
                host=host,
                port=port,
                backlog=backlog,
                max_frame_bytes=max_frame_bytes,
                socket_timeout=socket_timeout,
                host_token=host_token,
            )

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._running = False
        self._bound_address: tuple[str, int] | None = None

        self._connections: dict[str, ClientConnection] = {}
        # Handler threads are tracked apart from ``_connections``: a connection
        # leaves the registry (LEAVE, EOF, forced disconnect) before its thread
        # exits, and ``stop()`` must still be able to join that thread. Dead
        # threads are pruned lazily, never by the exiting thread itself.
        self._client_threads: set[threading.Thread] = set()
        self._conn_seq = 0
        self._player_seq = 0

        self._handlers: dict[MessageType, MessageHandler] = {}
        self._on_message: MessageHandler | None = on_message
        self._on_disconnect: DisconnectHandler | None = on_disconnect

    @property
    def config(self) -> ServerConfig:
        """Return the immutable server configuration."""
        return self._config

    @property
    def is_running(self) -> bool:
        """Return ``True`` while the server is actively accepting connections."""
        with self._lock:
            return self._running

    @property
    def address(self) -> tuple[str, int] | None:
        """Return the bound ``(host, port)`` tuple once started, or ``None``."""
        with self._lock:
            return self._bound_address

    @property
    def host(self) -> str:
        """Return the bound host (or configured host before ``start()``)."""
        with self._lock:
            if self._bound_address is not None:
                return self._bound_address[0]
            return self._config.host

    @property
    def port(self) -> int:
        """Return the bound port (or configured port before ``start()``)."""
        with self._lock:
            if self._bound_address is not None:
                return self._bound_address[1]
            return self._config.port

    @property
    def connection_count(self) -> int:
        """Return the number of currently tracked client connections."""
        with self._lock:
            return len(self._connections)

    @property
    def connections(self) -> list[ClientConnection]:
        """Return a thread-safe snapshot of currently tracked connections."""
        with self._lock:
            return list(self._connections.values())

    def get_connection(self, conn_id: str) -> ClientConnection | None:
        """Look up a tracked connection by ``conn_id``."""
        with self._lock:
            return self._connections.get(conn_id)

    def get_connection_by_player(self, player_id: str) -> ClientConnection | None:
        """Look up a tracked connection by assigned ``player_id``."""
        with self._lock:
            for conn in self._connections.values():
                if conn.player_id == player_id:
                    return conn
            return None

    def register_handler(
        self, msg_type: MessageType | str, handler: MessageHandler
    ) -> None:
        """Register or replace a handler for a specific ``MessageType``."""
        resolved = msg_type if isinstance(msg_type, MessageType) else MessageType(msg_type)
        with self._lock:
            self._handlers[resolved] = handler

    def unregister_handler(self, msg_type: MessageType | str) -> None:
        """Remove a registered handler for ``msg_type`` if present."""
        resolved = msg_type if isinstance(msg_type, MessageType) else MessageType(msg_type)
        with self._lock:
            self._handlers.pop(resolved, None)

    def set_on_message(self, callback: MessageHandler | None) -> None:
        """Set or clear the fallback message handler."""
        with self._lock:
            self._on_message = callback

    def set_on_disconnect(self, callback: DisconnectHandler | None) -> None:
        """Set or clear the disconnect callback."""
        with self._lock:
            self._on_disconnect = callback

    def __enter__(self) -> CardyServer:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()

    def start(self) -> None:
        """Bind the TCP listening socket and launch the daemon accept-loop thread."""
        with self._lock:
            if self._running:
                raise RuntimeError("CardyServer is already running.")

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.settimeout(self._config.socket_timeout)
                sock.bind((self._config.host, self._config.port))
                sock.listen(self._config.backlog)
                sockname = sock.getsockname()
                bound_addr = (str(sockname[0]), int(sockname[1]))
            except OSError:
                try:
                    sock.close()
                except OSError:
                    pass
                raise

            self._stop_event.clear()
            self._listen_sock = sock
            self._bound_address = bound_addr
            self._running = True

            accept_thread = threading.Thread(
                target=self._accept_loop,
                name=f"cardy-server-accept-{bound_addr[1]}",
                daemon=True,
            )
            self._accept_thread = accept_thread
            accept_thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop accepting, close all sockets, and join server threads cleanly."""
        with self._lock:
            was_running = self._running or self._listen_sock is not None
            self._running = False
            self._stop_event.set()

            listen_sock = self._listen_sock
            self._listen_sock = None
            accept_thread = self._accept_thread
            self._accept_thread = None

            active_conns = list(self._connections.values())
            self._connections.clear()
            client_threads = list(self._client_threads)

        if listen_sock is not None:
            try:
                listen_sock.close()
            except OSError:
                pass

        for conn in active_conns:
            if conn.disconnect_reason is None:
                conn.disconnect_reason = "server_stop"
            conn.close_socket()

        current = threading.current_thread()
        if accept_thread is not None and accept_thread is not current and accept_thread.is_alive():
            accept_thread.join(timeout=timeout)

        # Join every handler thread, including those whose connection already
        # left the registry and are still finishing ``on_disconnect``.
        for thread in client_threads:
            if thread is not current and thread.is_alive():
                thread.join(timeout=timeout)

        with self._lock:
            self._client_threads.difference_update(
                [thread for thread in client_threads if not thread.is_alive()]
            )

        if was_running:
            logger.debug("CardyServer stopped cleanly.")

    def assign_player_identity(
        self,
        conn_id: str,
        player_id: str,
        username: str,
        *,
        is_host: bool = False,
    ) -> ClientConnection | None:
        """Update a tracked connection's player identity under the registry lock."""
        with self._lock:
            conn = self._connections.get(conn_id)
            if conn is None:
                return None
            conn.player_id = player_id
            conn.username = username
            conn.is_host = is_host
            conn.joined = True
            return conn

    def send_to_connection(
        self,
        conn_id: str,
        msg_type: MessageType | str,
        payload: Mapping[str, Any] | None = None,
    ) -> bool:
        """Send a framed wire message to a specific ``conn_id``."""
        envelope = make_message(msg_type, payload)
        with self._lock:
            conn = self._connections.get(conn_id)
        if conn is None:
            return False
        return self._send_envelope(conn, envelope)

    def send_to_player(
        self,
        player_id: str,
        msg_type: MessageType | str,
        payload: Mapping[str, Any] | None = None,
    ) -> bool:
        """Send a framed wire message to the connection matching ``player_id``."""
        envelope = make_message(msg_type, payload)
        conn = self.get_connection_by_player(player_id)
        if conn is None:
            return False
        return self._send_envelope(conn, envelope)

    def send_error(self, conn_id: str, code: str, message: str) -> bool:
        """Send an ``ERROR`` wire message to ``conn_id``."""
        return self.send_to_connection(
            conn_id,
            MessageType.ERROR,
            {"code": code, "message": message},
        )

    def broadcast_raw(
        self,
        msg_type: MessageType | str,
        payload: Mapping[str, Any] | None = None,
        *,
        joined_only: bool = False,
        exclude_conn_ids: Collection[str] | None = None,
    ) -> int:
        """Broadcast a single wire message to connected clients."""
        envelope = make_message(msg_type, payload)
        excluded = set(exclude_conn_ids) if exclude_conn_ids else set()
        sent_count = 0
        failed_conn_ids: list[str] = []
        for conn in self.connections:
            if conn.conn_id in excluded:
                continue
            if joined_only and not conn.joined:
                continue
            if self._send_envelope(conn, envelope, disconnect_on_error=False):
                sent_count += 1
            else:
                failed_conn_ids.append(conn.conn_id)
        for conn_id in failed_conn_ids:
            self.disconnect_connection(conn_id, notify=True)
        return sent_count

    def broadcast_per_connection(
        self,
        payload_factory: Callable[
            [ClientConnection], tuple[MessageType | str, Mapping[str, Any]] | None
        ],
        *,
        joined_only: bool = True,
    ) -> int:
        """Send customized messages per connection using *payload_factory*."""
        sent_count = 0
        failed_conn_ids: list[str] = []
        for conn in self.connections:
            if joined_only and not conn.joined:
                continue
            item = payload_factory(conn)
            if item is None:
                continue
            msg_type, payload = item
            envelope = make_message(msg_type, payload)
            if self._send_envelope(conn, envelope, disconnect_on_error=False):
                sent_count += 1
            else:
                failed_conn_ids.append(conn.conn_id)
        for conn_id in failed_conn_ids:
            self.disconnect_connection(conn_id, notify=True)
        return sent_count

    def disconnect_connection(
        self,
        conn_id: str,
        *,
        notify: bool = True,
        reason: str | None = None,
    ) -> bool:
        """Remove and close a client connection, optionally firing ``on_disconnect``."""
        with self._lock:
            conn = self._connections.pop(conn_id, None)
            on_disconnect = self._on_disconnect if notify else None
        if conn is None:
            return False
        if conn.disconnect_reason is None:
            conn.disconnect_reason = reason if reason is not None else "disconnected"
        conn.close_socket()
        if on_disconnect is not None:
            try:
                on_disconnect(conn)
            except Exception:
                logger.exception("Unhandled error in on_disconnect callback for %s.", conn_id)
        return True

    def _send_envelope(
        self,
        conn: ClientConnection,
        envelope: dict[str, Any],
        *,
        disconnect_on_error: bool = True,
    ) -> bool:
        send_failed = False
        with conn._send_lock:
            if conn.closed:
                send_failed = True
            else:
                try:
                    send_message(
                        conn.sock,
                        envelope,
                        max_bytes=self._config.max_frame_bytes,
                    )
                    return True
                except OSError as exc:
                    if conn.disconnect_reason is None:
                        conn.disconnect_reason = f"send_error:{type(exc).__name__}"
                    send_failed = True
        if send_failed and disconnect_on_error:
            self.disconnect_connection(conn.conn_id, notify=True)
        return False

    def _send_error_safe(self, conn: ClientConnection, code: str, message: str) -> bool:
        """Send an ERROR frame, truncating the message if max_frame_bytes is small."""
        for candidate in (message, message[:32], "Error."):
            try:
                return self._send_envelope(
                    conn,
                    make_message(
                        MessageType.ERROR,
                        {"code": code, "message": candidate},
                    ),
                )
            except FrameTooLargeError:
                continue
        return False

    def _accept_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    listen_sock = self._listen_sock
                if listen_sock is None:
                    break

                try:
                    client_sock, raw_addr = listen_sock.accept()
                except TimeoutError:
                    continue
                except (ConnectionResetError, ConnectionAbortedError, InterruptedError):
                    if self._stop_event.is_set():
                        break
                    continue
                except OSError:
                    if self._stop_event.is_set():
                        break
                    logger.exception("Accept loop socket error.")
                    break

                if self._stop_event.is_set():
                    try:
                        client_sock.close()
                    except OSError:
                        pass
                    break

                addr = (str(raw_addr[0]), int(raw_addr[1]))
                try:
                    client_sock.settimeout(self._config.socket_timeout)
                except OSError:
                    try:
                        client_sock.close()
                    except OSError:
                        pass
                    continue

                with self._lock:
                    if self._stop_event.is_set() or not self._running:
                        try:
                            client_sock.close()
                        except OSError:
                            pass
                        break
                    self._conn_seq += 1
                    conn_id = f"conn-{self._conn_seq}"
                    conn = ClientConnection(
                        conn_id=conn_id,
                        sock=client_sock,
                        addr=addr,
                        reader=FrameReader(max_bytes=self._config.max_frame_bytes),
                    )
                    thread = threading.Thread(
                        target=self._client_loop,
                        args=(conn,),
                        name=f"cardy-client-{conn_id}",
                        daemon=True,
                    )
                    conn.thread = thread
                    self._connections[conn_id] = conn
                    self._client_threads.difference_update(
                        [t for t in self._client_threads if not t.is_alive()]
                    )
                    self._client_threads.add(thread)
                    try:
                        thread.start()
                    except Exception:
                        self._connections.pop(conn_id, None)
                        self._client_threads.discard(thread)
                        conn.close_socket()
                        logger.exception("Failed to start client handler thread for %s.", conn_id)
        finally:
            if not self._stop_event.is_set():
                with self._lock:
                    if self._accept_thread is threading.current_thread():
                        self._running = False

    def _client_loop(self, conn: ClientConnection) -> None:
        try:
            while not self._stop_event.is_set() and not conn.closed:
                try:
                    raw_obj = conn.reader.recv_message(conn.sock)
                except TimeoutError:
                    continue
                except FrameTooLargeError as exc:
                    if conn.disconnect_reason is None:
                        conn.disconnect_reason = "frame_too_large"
                    self._send_error_safe(conn, "FRAME_TOO_LARGE", str(exc))
                    break
                except MalformedFrameError as exc:
                    if "Unexpected EOF" in str(exc):
                        if conn.disconnect_reason is None:
                            conn.disconnect_reason = "unexpected_eof"
                        break
                    self._send_error_safe(conn, "INVALID_FRAME", str(exc))
                    continue
                except OSError as exc:
                    if conn.disconnect_reason is None:
                        conn.disconnect_reason = f"socket_error:{type(exc).__name__}"
                    break

                if raw_obj is None:
                    if conn.disconnect_reason is None:
                        conn.disconnect_reason = "eof"
                    break

                try:
                    wire_msg = parse_message(raw_obj)
                except ProtocolMessageError as exc:
                    self._send_error_safe(conn, "INVALID_MESSAGE", str(exc))
                    continue

                should_continue = self._dispatch_message(conn, wire_msg)
                if not should_continue:
                    break
        finally:
            self.disconnect_connection(conn.conn_id, notify=True)

    def _dispatch_message(self, conn: ClientConnection, wire_msg: WireMessage) -> bool:
        with self._lock:
            handler = self._handlers.get(wire_msg.type)
            fallback = self._on_message

        try:
            if handler is not None:
                handler(conn, wire_msg)
                return not conn.closed

            if wire_msg.type is MessageType.JOIN:
                self._handle_default_join(conn, wire_msg)
                return not conn.closed

            if wire_msg.type is MessageType.LEAVE:
                self._handle_default_leave(conn, wire_msg)
                return False

            if fallback is not None:
                fallback(conn, wire_msg)
                return not conn.closed

            if not conn.joined:
                self.send_error(
                    conn.conn_id,
                    "HANDSHAKE_REQUIRED",
                    "First message must be JOIN before sending other commands.",
                )
            else:
                self.send_error(
                    conn.conn_id,
                    "UNSUPPORTED_MESSAGE",
                    f"No handler registered for message type '{wire_msg.type.value}'.",
                )
            return True
        except EngineError as exc:
            self._send_error_safe(conn, exc.code, str(exc))
            return not conn.closed
        except Exception:
            logger.exception(
                "Unhandled exception dispatching %s for %s.",
                wire_msg.type.value,
                conn.conn_id,
            )
            self._send_error_safe(conn, "INTERNAL_ERROR", "Internal server error.")
            return not conn.closed

    def _handle_default_join(self, conn: ClientConnection, wire_msg: WireMessage) -> None:
        raw_username = wire_msg.payload.get("username")
        if not isinstance(raw_username, str) or not raw_username.strip():
            self.send_error(
                conn.conn_id,
                "INVALID_JOIN",
                "JOIN payload field 'username' must be a non-empty string.",
            )
            return
        username = raw_username.strip()

        raw_token = wire_msg.payload.get("host_token")
        if raw_token is not None and not isinstance(raw_token, str):
            self.send_error(
                conn.conn_id,
                "INVALID_JOIN",
                "JOIN payload field 'host_token' must be a string or null.",
            )
            return

        error_to_send: tuple[str, str] | None = None
        with self._lock:
            if conn.joined:
                error_to_send = (
                    "ALREADY_JOINED",
                    "Connection has already completed JOIN handshake.",
                )
            else:
                host_exists = any(c.joined and c.is_host for c in self._connections.values())

                if self._config.host_token is not None:
                    if raw_token is None:
                        is_host = False
                    elif raw_token == self._config.host_token:
                        if host_exists:
                            error_to_send = (
                                "HOST_ALREADY_EXISTS",
                                "A host player is already connected.",
                            )
                        else:
                            is_host = True
                    else:
                        error_to_send = (
                            "INVALID_HOST_TOKEN",
                            "Provided host_token is invalid.",
                        )
                else:
                    is_host = not host_exists

                if error_to_send is None:
                    self._player_seq += 1
                    player_id = f"player-{self._player_seq}"
                    conn.player_id = player_id
                    conn.username = username
                    conn.is_host = is_host
                    conn.joined = True

        if error_to_send is not None:
            self.send_error(conn.conn_id, *error_to_send)
            return

        self.send_to_connection(
            conn.conn_id,
            MessageType.WELCOME,
            {
                "player_id": player_id,
                "username": username,
                "is_host": is_host,
            },
        )

    def _handle_default_leave(self, conn: ClientConnection, _wire_msg: WireMessage) -> None:
        self.disconnect_connection(conn.conn_id, notify=True, reason="leave")


__all__ = [
    "CardyServer",
    "ClientConnection",
    "DisconnectHandler",
    "MessageHandler",
    "ServerConfig",
]

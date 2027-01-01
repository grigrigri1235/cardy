"""Client-side TCP networking layer for cardy."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import logging
import queue
import socket
import threading
from typing import Any

from cardy.contracts.engine import ACTION_PASS, ACTION_PLAY
from cardy.protocol.framing import (
    DEFAULT_MAX_FRAME_BYTES,
    FrameReader,
    FramingError,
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

_MIN_PORT = 1
_MAX_PORT = 65535
_THREAD_JOIN_TIMEOUT = 2.0


class ClientError(Exception):
    """Base exception for client networking errors."""

    code: str = "CLIENT_ERROR"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code or type(self).code


class ClientValidationError(ClientError, ValueError):
    """Raised when client connection or command arguments fail validation."""

    code: str = "VALIDATION_ERROR"


class ConnectionClosedError(ClientError):
    """Raised when the connection to the server is closed or lost."""

    code: str = "CONNECTION_CLOSED"


def _validate_host(host: Any) -> str:
    if not isinstance(host, str) or not host.strip():
        raise ClientValidationError("Host must be a non-empty string.")
    return host.strip()


def _validate_port(port: Any) -> int:
    if isinstance(port, bool) or not isinstance(port, int):
        raise ClientValidationError(
            f"Port must be an integer between {_MIN_PORT} and {_MAX_PORT}, got {type(port).__name__}."
        )
    if port < _MIN_PORT or port > _MAX_PORT:
        raise ClientValidationError(
            f"Port must be between {_MIN_PORT} and {_MAX_PORT}, got {port}."
        )
    return port


def _validate_username(username: Any) -> str:
    if not isinstance(username, str) or not username.strip():
        raise ClientValidationError("Username must be a non-empty string.")
    return username.strip()


def _validate_timeout(timeout: Any) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ClientValidationError(
            f"Timeout must be a positive number, got {type(timeout).__name__}."
        )
    resolved = float(timeout)
    if resolved <= 0.0:
        raise ClientValidationError(f"Timeout must be positive, got {timeout}.")
    return resolved


def _close_socket_quietly(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class CardyClient:
    """Windows-safe TCP client for connecting to a cardy server."""

    def __init__(
        self,
        on_message: Callable[[WireMessage], None] | None = None,
        on_disconnect: Callable[[Exception | None], None] | None = None,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
    ) -> None:
        if isinstance(max_frame_bytes, bool) or not isinstance(max_frame_bytes, int) or max_frame_bytes <= 0:
            raise ClientValidationError(
                f"max_frame_bytes must be a positive integer, got {max_frame_bytes}."
            )

        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._max_frame_bytes = max_frame_bytes

        self._state_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._stop_event = threading.Event()

        self._sock: socket.socket | None = None
        self._reader: FrameReader | None = None
        self._recv_thread: threading.Thread | None = None
        self._incoming: queue.Queue[WireMessage | None] = queue.Queue()

        self._connected = False
        self._host: str | None = None
        self._port: int | None = None
        self._player_id: str | None = None
        self._username: str | None = None
        self._is_host = False

    @property
    def is_connected(self) -> bool:
        """Whether the client currently holds an active server connection."""
        with self._state_lock:
            return self._connected

    @property
    def host(self) -> str | None:
        """Connected server host/IP address, if set."""
        return self._host

    @property
    def port(self) -> int | None:
        """Connected server TCP port, if set."""
        return self._port

    @property
    def player_id(self) -> str | None:
        """Assigned player ID from the server ``WELCOME`` message."""
        return self._player_id

    @property
    def username(self) -> str | None:
        """Player username confirmed by the server."""
        return self._username

    @property
    def is_host(self) -> bool:
        """Whether this client was granted host privileges."""
        return self._is_host

    def connect(
        self,
        host: str,
        port: int,
        username: str,
        host_token: str | None = None,
        timeout: float = 5.0,
    ) -> WireMessage:
        """Connect over TCP, perform the ``JOIN``/``WELCOME`` handshake, and start receiving."""
        clean_host = _validate_host(host)
        clean_port = _validate_port(port)
        clean_username = _validate_username(username)
        clean_timeout = _validate_timeout(timeout)

        if host_token is not None and not isinstance(host_token, str):
            raise ClientValidationError(
                f"host_token must be a string or None, got {type(host_token).__name__}."
            )

        with self._state_lock:
            if self._connected:
                raise ClientError("Client is already connected.", code="ALREADY_CONNECTED")

        sock: socket.socket | None = None
        reader = FrameReader(max_bytes=self._max_frame_bytes)
        try:
            sock = socket.create_connection((clean_host, clean_port), timeout=clean_timeout)
            sock.settimeout(clean_timeout)

            join_payload: dict[str, Any] = {"username": clean_username}
            if host_token is not None:
                join_payload["host_token"] = host_token

            send_message(
                sock,
                make_message(MessageType.JOIN, join_payload),
                max_bytes=self._max_frame_bytes,
            )

            raw = reader.recv_message(sock)
            if raw is None:
                raise ConnectionClosedError("Server closed connection during handshake.")

            welcome_msg = parse_message(raw)
            if welcome_msg.type is MessageType.ERROR:
                err_code = str(welcome_msg.payload.get("code") or "JOIN_REJECTED")
                err_message = str(welcome_msg.payload.get("message") or "Server rejected JOIN.")
                raise ClientError(err_message, code=err_code)

            if welcome_msg.type is not MessageType.WELCOME:
                raise ClientError(
                    f"Expected WELCOME during handshake, got {welcome_msg.type.value}.",
                    code="UNEXPECTED_HANDSHAKE_RESPONSE",
                )

            player_id = welcome_msg.payload.get("player_id")
            if not isinstance(player_id, str) or not player_id:
                raise ClientError(
                    "Invalid WELCOME payload: missing 'player_id'.",
                    code="INVALID_WELCOME",
                )

            welcome_username = welcome_msg.payload.get("username", clean_username)
            if not isinstance(welcome_username, str) or not welcome_username:
                raise ClientError(
                    "Invalid WELCOME payload: invalid 'username'.",
                    code="INVALID_WELCOME",
                )

            is_host = welcome_msg.payload.get("is_host", False)
            if not isinstance(is_host, bool):
                raise ClientError(
                    "Invalid WELCOME payload: invalid 'is_host'.",
                    code="INVALID_WELCOME",
                )

            # Switch to blocking recv for the background receiver thread so idle
            # periods do not raise TimeoutError mid-stream in FrameReader.
            sock.settimeout(None)
        except ClientError:
            _close_socket_quietly(sock)
            raise
        except TimeoutError as exc:
            _close_socket_quietly(sock)
            raise ClientError(
                f"Connection or handshake to {clean_host}:{clean_port} timed out.",
                code="TIMEOUT",
            ) from exc
        except (FramingError, ProtocolMessageError) as exc:
            _close_socket_quietly(sock)
            raise ClientError(
                f"Protocol error during handshake: {exc}",
                code="PROTOCOL_ERROR",
            ) from exc
        except OSError as exc:
            _close_socket_quietly(sock)
            raise ClientError(
                f"Failed to connect to {clean_host}:{clean_port}: {exc}",
                code="CONNECTION_FAILED",
            ) from exc

        with self._state_lock:
            self._stop_event.clear()
            self._incoming = queue.Queue()
            self._sock = sock
            self._reader = reader
            self._host = clean_host
            self._port = clean_port
            self._player_id = player_id
            self._username = welcome_username
            self._is_host = is_host
            self._connected = True

            thread = threading.Thread(
                target=self._recv_loop,
                args=(sock, reader),
                name=f"cardy-client-{player_id}",
                daemon=True,
            )
            self._recv_thread = thread
            thread.start()

        return welcome_msg

    def send(
        self,
        msg_type: MessageType | str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """Encode and send a wire protocol message to the connected server."""
        envelope = make_message(msg_type, payload)

        with self._send_lock:
            with self._state_lock:
                sock = self._sock
                connected = self._connected

            if not connected or sock is None:
                raise ConnectionClosedError("Cannot send message: client is not connected.")

            try:
                send_message(sock, envelope, max_bytes=self._max_frame_bytes)
            except OSError as exc:
                self._mark_disconnected(sock)
                raise ConnectionClosedError(f"Failed to send message: {exc}") from exc

    def send_start_game(self) -> None:
        """Send a ``START_GAME`` command to the server."""
        self.send(MessageType.START_GAME, {})

    # DEPRECATED — remove in S3-G1
    def send_play_card(self, card_id: str) -> None:
        """Send a ``PLAY_CARD`` command for *card_id* to the server."""
        if not isinstance(card_id, str) or not card_id.strip():
            raise ClientValidationError("card_id must be a non-empty string.")
        self.send(MessageType.PLAY_CARD, {"card_id": card_id})

    def send_action(self, action_type: str, payload: Mapping[str, Any] | None = None) -> None:
        """Send an ``ACTION`` command with *action_type* and *payload* to the server."""
        if not isinstance(action_type, str) or not action_type.strip():
            raise ClientValidationError("action_type must be a non-empty string.")
        if payload is None:
            payload = {}
        elif not isinstance(payload, Mapping):
            raise ClientValidationError("payload must be a mapping.")
        self.send(
            MessageType.ACTION,
            {"action_type": action_type, "payload": dict(payload)},
        )

    # DEPRECATED — remove in S3-G1
    def send_play(self, card_ids: Sequence[str]) -> None:
        """Send an ``ACTION`` play command for one or more *card_ids*."""
        if isinstance(card_ids, (str, bytes)) or not isinstance(card_ids, Sequence):
            raise ClientValidationError("card_ids must be a non-empty list of card id strings.")
        ids = list(card_ids)
        if not ids:
            raise ClientValidationError("card_ids must not be empty.")
        for cid in ids:
            if not isinstance(cid, str) or not cid.strip():
                raise ClientValidationError("card_ids must contain only non-empty strings.")
        if len(set(ids)) != len(ids):
            raise ClientValidationError("card_ids must not contain duplicates.")
        self.send_action(ACTION_PLAY, {"card_ids": ids})

    # DEPRECATED — remove in S3-G1
    def send_pass(self) -> None:
        """Send an ``ACTION`` pass command."""
        self.send_action(ACTION_PASS, {})

    def receive(self, timeout: float | None = None) -> WireMessage | None:
        """Wait for and return the next incoming ``WireMessage``, or ``None`` on timeout/EOF."""
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 0:
                raise ClientValidationError(
                    f"timeout must be None or a non-negative number, got {timeout}."
                )

        if not self.is_connected and self._incoming.empty():
            return None

        try:
            if timeout == 0:
                item = self._incoming.get_nowait()
            else:
                item = self._incoming.get(timeout=timeout)
        except queue.Empty:
            return None

        return item

    def poll_messages(self) -> list[WireMessage]:
        """Drain and return all currently queued incoming messages without blocking."""
        messages: list[WireMessage] = []
        while True:
            try:
                item = self._incoming.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                messages.append(item)
        return messages

    def close(self) -> None:
        """Send ``LEAVE`` best-effort, close the TCP socket, and stop the receiver thread."""
        with self._state_lock:
            self._stop_event.set()
            sock = self._sock
            thread = self._recv_thread
            was_connected = self._connected
            self._connected = False
            self._sock = None

        if was_connected and sock is not None:
            try:
                with self._send_lock:
                    send_message(
                        sock,
                        make_message(MessageType.LEAVE, {}),
                        max_bytes=self._max_frame_bytes,
                    )
            except (OSError, FramingError):
                pass

        _close_socket_quietly(sock)
        self._incoming.put(None)

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_THREAD_JOIN_TIMEOUT)
            if not thread.is_alive():
                with self._state_lock:
                    if self._recv_thread is thread:
                        self._recv_thread = None

    def __enter__(self) -> CardyClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _mark_disconnected(self, sock: socket.socket) -> bool:
        with self._state_lock:
            if self._sock is not sock and not self._connected:
                return False
            if self._sock is sock:
                self._connected = False
                self._sock = None
                return True
            return False

    def _recv_loop(self, sock: socket.socket, reader: FrameReader) -> None:
        disconnect_reason: Exception | None = None
        try:
            while not self._stop_event.is_set():
                raw = reader.recv_message(sock)
                if raw is None:
                    if not self._stop_event.is_set():
                        disconnect_reason = ConnectionClosedError("Server closed connection.")
                    break
                msg = parse_message(raw)
                self._incoming.put(msg)
                if self._on_message is not None:
                    try:
                        self._on_message(msg)
                    except Exception:
                        logger.exception("Unhandled exception in on_message callback.")
        except (FramingError, ProtocolMessageError) as exc:
            if not self._stop_event.is_set():
                disconnect_reason = ClientError(
                    f"Protocol error from server: {exc}",
                    code="PROTOCOL_ERROR",
                )
        except OSError as exc:
            if not self._stop_event.is_set():
                disconnect_reason = ConnectionClosedError(f"Connection lost: {exc}")
        finally:
            try:
                self._mark_disconnected(sock)
                _close_socket_quietly(sock)
                self._incoming.put(None)

                if not self._stop_event.is_set() and self._on_disconnect is not None:
                    try:
                        self._on_disconnect(disconnect_reason)
                    except Exception:
                        logger.exception("Unhandled exception in on_disconnect callback.")
            finally:
                with self._state_lock:
                    if self._recv_thread is threading.current_thread():
                        self._recv_thread = None


__all__ = [
    "CardyClient",
    "ClientError",
    "ClientValidationError",
    "ConnectionClosedError",
]

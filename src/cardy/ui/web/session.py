"""One browser-facing game session on top of the TCP client (#139).

No web package is imported here. Messages for a browser are plain
``{"type", "payload"}`` dicts put on an ``asyncio.Queue``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import logging
from pathlib import Path
import threading
from typing import Any

from cardy.networking.client import ClientError, ConnectionClosedError
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.framing import FramingError
from cardy.protocol.messages import WireMessage
from cardy.ui.app import _cleanup_session
from cardy.ui.start_screen import EngineFactory, StartScreenResult, host_game, join_game

logger = logging.getLogger(__name__)

# Client error codes that describe a local network failure, not a server refusal.
_LOCAL_CONNECT_CODES = frozenset(
    {
        "CLIENT_ERROR",
        "CONNECTION_CLOSED",
        "CONNECTION_FAILED",
        "INVALID_WELCOME",
        "PROTOCOL_ERROR",
        "TIMEOUT",
        "UNEXPECTED_HANDSHAKE_RESPONSE",
        "VALIDATION_ERROR",
    }
)

_Callbacks = tuple[
    Callable[[WireMessage], None], Callable[[Exception | None], None]
]


class BridgeError(Exception):
    """Raised when hosting or joining a game fails."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _error(code: str, message: str) -> dict[str, Any]:
    return {"type": "ERROR", "payload": {"code": code, "message": message}}


def _invalid(message: str) -> dict[str, Any]:
    return _error("INVALID_WS_MESSAGE", message)


def _not_connected() -> dict[str, Any]:
    return _error("NOT_CONNECTED", "Not connected to a game.")


class WebSessionBridge:
    """Owns one game session and connects it to any number of browsers.

    The lock is never held during network calls, so neither the event loop nor
    the client's receive thread waits for a connect or a close.
    """

    def __init__(
        self,
        *,
        engine_factory: EngineFactory | None = None,
        shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
        socket_timeout: float = 0.25,
        connect_timeout: float = 5.0,
    ) -> None:
        self._engine_factory = engine_factory
        self._shutdown_mode = shutdown_mode
        self._socket_timeout = socket_timeout
        self._connect_timeout = connect_timeout

        self._lock = threading.RLock()
        self._browsers: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._session: StartScreenResult | None = None
        self._connecting = False
        # Bumped on every new or ended session, so old callbacks are ignored.
        self._epoch = 0
        self._clear_cache()

    # -- session -------------------------------------------------------

    def host(
        self,
        config_path: str | Path,
        username: str,
        *,
        bind_host: str = "127.0.0.1",
        bind_port: int = 0,
    ) -> dict[str, Any]:
        """Start a server for *config_path*, join it, and return the session info."""

        def start(callbacks: _Callbacks) -> StartScreenResult:
            on_message, on_disconnect = callbacks
            return host_game(
                config_path,
                username,
                engine_factory=self._engine_factory,
                bind_host=bind_host,
                bind_port=bind_port,
                shutdown_mode=self._shutdown_mode,
                socket_timeout=self._socket_timeout,
                connect_timeout=self._connect_timeout,
                on_message=on_message,
                on_disconnect=on_disconnect,
            )

        return self._open(start, "HOST_FAILED")

    def join(self, host: str, port: int, username: str) -> dict[str, Any]:
        """Join a running server and return the session info."""

        def start(callbacks: _Callbacks) -> StartScreenResult:
            on_message, on_disconnect = callbacks
            return join_game(
                host,
                port,
                username,
                connect_timeout=self._connect_timeout,
                on_message=on_message,
                on_disconnect=on_disconnect,
            )

        return self._open(start, "CONNECT_FAILED")

    def disconnect(self) -> None:
        """Leave the game and stop a hosted server. Safe to call twice."""
        with self._lock:
            old = self._detach()
        if old is not None:
            _cleanup_session(old)
        with self._lock:
            self._broadcast(self._info_message())

    def session_info(self) -> dict[str, Any]:
        """Return the ``SESSION_INFO`` payload."""
        with self._lock:
            session = self._session
            if session is None:
                return {
                    "connected": False,
                    "player_id": None,
                    "username": None,
                    "host": None,
                    "port": None,
                    "join_address": None,
                    "is_host": False,
                    "game_name": None,
                }
            return {
                "connected": session.client.is_connected,
                "player_id": session.client.player_id,
                "username": session.username,
                "host": session.host,
                "port": session.port,
                "join_address": f"{session.host}:{session.port}",
                "is_host": session.mode == "host",
                # A joiner has no config, so no name here.
                "game_name": None if session.config is None else session.config.game_name,
            }

    def _open(
        self,
        start: Callable[[_Callbacks], StartScreenResult],
        failure_code: str,
    ) -> dict[str, Any]:
        with self._lock:
            if self._connecting or (
                self._session is not None and self._session.client.is_connected
            ):
                raise BridgeError("ALREADY_CONNECTED", "Already connected to a game.")
            self._connecting = True
            old = self._detach()
            epoch = self._epoch

        try:
            if old is not None:
                _cleanup_session(old)
            try:
                session = start(self._callbacks(epoch))
            except Exception as exc:
                code = failure_code
                if failure_code == "CONNECT_FAILED" and isinstance(exc, ClientError):
                    if exc.code not in _LOCAL_CONNECT_CODES:
                        code = exc.code
                logger.info("Could not open a game session: %s", exc)
                with self._lock:
                    if epoch == self._epoch:
                        self._clear_cache()
                raise BridgeError(code, str(exc)) from exc

            with self._lock:
                cancelled = epoch != self._epoch
                if not cancelled:
                    self._session = session
                    self._connecting = False
                    session.client.poll_messages()
                    info = self.session_info()
                    for message in self._snapshot():
                        self._broadcast(message)
            if cancelled:
                _cleanup_session(session)
                raise BridgeError(failure_code, "Cancelled by a disconnect.")
            return info
        finally:
            with self._lock:
                self._connecting = False

    def _detach(self) -> StartScreenResult | None:
        """Forget the current session and its messages. Call with the lock held."""
        old, self._session = self._session, None
        self._epoch += 1
        self._clear_cache()
        return old

    def _clear_cache(self) -> None:
        self._last_lobby: dict[str, Any] | None = None
        self._last_state: dict[str, Any] | None = None
        self._last_game_over: dict[str, Any] | None = None
        self._lost: dict[str, Any] | None = None

    # -- client -> browser ---------------------------------------------

    def _callbacks(self, epoch: int) -> _Callbacks:
        """Client callbacks that go quiet once their session has ended."""

        def on_message(message: WireMessage) -> None:
            with self._lock:
                if epoch != self._epoch:
                    return
                self.handle_message(message)
                if self._session is not None:
                    # The client also queues every message; nobody else reads it.
                    self._session.client.poll_messages()

        def on_disconnect(exc: Exception | None) -> None:
            with self._lock:
                if epoch == self._epoch:
                    self.handle_disconnect(exc)

        return on_message, on_disconnect

    def handle_message(self, msg: WireMessage | Mapping[str, Any]) -> None:
        """Cache a server message and pass it on unchanged."""
        data = msg.to_dict() if isinstance(msg, WireMessage) else dict(msg)
        msg_type = data.get("type")
        with self._lock:
            if msg_type == "LOBBY_UPDATE":
                self._last_lobby = data
            elif msg_type == "STATE_UPDATE":
                self._last_state = data
            elif msg_type == "GAME_OVER":
                self._last_game_over = data
            if not self._connecting:
                self._broadcast(data)

    def handle_disconnect(self, exc: Exception | None) -> None:
        """Record that the server dropped the connection and tell the browsers."""
        with self._lock:
            self._lost = {
                "type": "LOCAL_DISCONNECT",
                "payload": {
                    "reason": None if exc is None else str(exc),
                    "after_game_over": self._last_game_over is not None,
                },
            }
            if not self._connecting:
                self._broadcast(self._lost)

    # -- browsers ------------------------------------------------------

    def subscribe(
        self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue
    ) -> None:
        """Add a browser. It first gets the session info and the snapshot."""
        with self._lock:
            self._browsers[queue] = loop
            messages = (
                [self._info_message()] if self._connecting else self._snapshot()
            )
            for message in messages:
                self._put(loop, queue, message)

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._browsers.pop(queue, None)

    def _info_message(self) -> dict[str, Any]:
        return {"type": "SESSION_INFO", "payload": self.session_info()}

    def _snapshot(self) -> list[dict[str, Any]]:
        cached = (
            self._last_lobby,
            self._last_state,
            self._last_game_over,
            self._lost,
        )
        return [self._info_message(), *(m for m in cached if m is not None)]

    def _broadcast(self, message: dict[str, Any]) -> None:
        for queue, loop in list(self._browsers.items()):
            self._put(loop, queue, message)

    def _put(
        self,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue,
        message: dict[str, Any],
    ) -> None:
        """Hand *message* to the browser's event loop without ever waiting."""
        try:
            loop.call_soon_threadsafe(queue.put_nowait, message)
        except RuntimeError:  # the loop is closed
            self._browsers.pop(queue, None)

    # -- browser -> client ---------------------------------------------

    def send(self, message: Any) -> dict[str, Any] | None:
        """Handle one browser message. Return an ``ERROR`` message or ``None``."""
        if not isinstance(message, Mapping):
            return _invalid("Message must be a JSON object.")
        msg_type = message.get("type")
        payload = message.get("payload")
        if payload is None:
            payload = {}
        if msg_type not in ("START_GAME", "ACTION", "LEAVE"):
            return _invalid("Unknown message type.")
        if not isinstance(payload, Mapping):
            return _invalid("'payload' must be an object.")

        if msg_type == "ACTION":
            action_type = payload.get("action_type")
            if not isinstance(action_type, str) or not action_type.strip():
                return _invalid("'action_type' must be a non-empty string.")
            action_payload = payload.get("payload")
            if action_payload is None:
                action_payload = {}
            if not isinstance(action_payload, Mapping):
                return _invalid("The action 'payload' must be an object.")
        elif payload:
            return _invalid(f"{msg_type} takes no payload.")

        if msg_type == "LEAVE":
            self.disconnect()
            return None

        with self._lock:
            session = self._session
        if session is None or not session.client.is_connected:
            return _not_connected()
        try:
            if msg_type == "START_GAME":
                session.client.send_start_game()
            else:
                session.client.send_action(action_type, action_payload)
        except ConnectionClosedError:
            return _not_connected()
        except (FramingError, TypeError, ValueError) as exc:
            return _invalid(str(exc))
        return None


__all__ = ["BridgeError", "WebSessionBridge"]

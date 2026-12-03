"""Clean error formatting and unicast ERROR response dispatch (Issue #24)."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, NamedTuple

from cardy.contracts.errors import EngineError
from cardy.protocol.framing import (
    FrameTooLargeError,
    FramingError,
    MalformedFrameError,
)
from cardy.protocol.messages import ProtocolMessageError

if TYPE_CHECKING:
    from cardy.networking.router import GameSessionRouter
    from cardy.networking.server import CardyServer, ClientConnection

logger = logging.getLogger(__name__)

DEFAULT_ERROR_CODE = "INTERNAL_ERROR"
DEFAULT_ERROR_MESSAGE = "Internal server error."
DEFAULT_MAX_ERROR_MESSAGE_LENGTH = 512

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_CODE_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_TRACEBACK_RE = re.compile(
    r'Traceback \(most recent call last\):|File "[^"]+", line \d+',
    re.IGNORECASE,
)

_DEFAULT_MESSAGES_BY_CODE: dict[str, str] = {
    "OUT_OF_TURN": "It is not your turn.",
    "INVALID_CARD": "The selected card cannot be played.",
    "INVALID_ACTION": "That action is not valid in the current game state.",
    "PLAYER_NOT_FOUND": "Player not found.",
    "INVALID_CONFIG": "Game configuration is invalid.",
    "ENGINE_ERROR": "Action could not be completed.",
    "NOT_HOST": "Only the host can perform this action.",
    "NOT_ENOUGH_PLAYERS": "Not enough players to start the game.",
    "LOBBY_FULL": "Lobby is full.",
    "GAME_ALREADY_STARTED": "Game has already started.",
    "DUPLICATE_USERNAME": "Username is already taken.",
    "INVALID_USERNAME": "Username must be a non-empty string.",
    "INVALID_HOST_TOKEN": "Provided host token is invalid.",
    "HOST_ALREADY_EXISTS": "A host player is already connected.",
    "ALREADY_JOINED": "Connection has already joined.",
    "INVALID_CONNECTION": "Connection identifier is invalid.",
    "LOBBY_ERROR": "Lobby request could not be completed.",
    "HANDSHAKE_REQUIRED": "First message must be JOIN before sending other commands.",
    "FRAME_TOO_LARGE": "Message exceeds maximum allowed size.",
    "INVALID_FRAME": "Malformed message frame.",
    "INVALID_MESSAGE": "Invalid protocol message.",
    "INTERNAL_ERROR": DEFAULT_ERROR_MESSAGE,
}


class ErrorPayload(NamedTuple):
    """Normalized wire-safe error code and human-readable message."""

    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Convert to a wire ``ERROR`` payload dictionary."""
        return {"code": self.code, "message": self.message}


def sanitize_error_code(
    code: Any,
    *,
    default_code: str = DEFAULT_ERROR_CODE,
) -> str:
    """Normalize an error code into a clean non-empty uppercase token."""
    fallback = _normalize_code_token(default_code) or DEFAULT_ERROR_CODE
    if not isinstance(code, str):
        return fallback
    normalized = _normalize_code_token(code)
    return normalized or fallback


def _normalize_code_token(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", raw).strip()
    if not cleaned:
        return ""
    collapsed = _CODE_NON_ALNUM_RE.sub("_", cleaned).strip("_")
    return collapsed.upper()


def sanitize_error_message(
    message: Any,
    *,
    fallback: str = DEFAULT_ERROR_MESSAGE,
    max_length: int = DEFAULT_MAX_ERROR_MESSAGE_LENGTH,
) -> str:
    """Normalize whitespace, strip control characters/tracebacks, and bound length."""
    if isinstance(max_length, bool) or not isinstance(max_length, int) or max_length <= 0:
        raise ValueError(f"max_length must be a positive integer, got {max_length!r}.")

    safe_fallback = _clean_single_line(fallback) or DEFAULT_ERROR_MESSAGE
    if isinstance(message, str):
        cleaned = _clean_single_line(message)
        if not cleaned or _TRACEBACK_RE.search(cleaned):
            cleaned = safe_fallback
    else:
        cleaned = safe_fallback

    return _bound_length(cleaned, max_length)


def _clean_single_line(text: str) -> str:
    stripped = _CONTROL_CHARS_RE.sub(" ", text)
    return " ".join(stripped.split())


def _bound_length(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    if max_length <= 3:
        return text[:max_length]
    prefix = text[: max_length - 3].rstrip()
    if not prefix:
        return text[:max_length]
    return f"{prefix}..."


def _fallback_for_code(code: str) -> str:
    return _DEFAULT_MESSAGES_BY_CODE.get(code, "Request could not be completed.")


def format_error(
    exc: BaseException,
    *,
    default_code: str = DEFAULT_ERROR_CODE,
    max_message_length: int = DEFAULT_MAX_ERROR_MESSAGE_LENGTH,
) -> ErrorPayload:
    """Map an exception into a sanitized ``ErrorPayload(code, message)``.

    Known domain, lobby, framing, protocol, and ``ValueError`` exceptions retain
    their structured code and sanitized message, whereas unexpected internal
    exceptions are mapped to ``default_code`` with a generic user-facing message
    so stack traces and internal paths are never exposed to clients.
    """
    if (
        isinstance(max_message_length, bool)
        or not isinstance(max_message_length, int)
        or max_message_length <= 0
    ):
        raise ValueError(
            f"max_message_length must be a positive integer, got {max_message_length!r}."
        )

    safe_default_code = sanitize_error_code(default_code, default_code=DEFAULT_ERROR_CODE)

    if isinstance(exc, EngineError):
        raw_code = getattr(exc, "code", None) or type(exc).code
        code = sanitize_error_code(raw_code, default_code="ENGINE_ERROR")
        message = sanitize_error_message(
            str(exc),
            fallback=_fallback_for_code(code),
            max_length=max_message_length,
        )
        return ErrorPayload(code=code, message=message)

    if isinstance(exc, FrameTooLargeError):
        code = "FRAME_TOO_LARGE"
        message = sanitize_error_message(
            str(exc),
            fallback=_fallback_for_code(code),
            max_length=max_message_length,
        )
        return ErrorPayload(code=code, message=message)

    if isinstance(exc, MalformedFrameError):
        code = "INVALID_FRAME"
        message = sanitize_error_message(
            str(exc),
            fallback=_fallback_for_code(code),
            max_length=max_message_length,
        )
        return ErrorPayload(code=code, message=message)

    if isinstance(exc, FramingError):
        code = "INVALID_FRAME"
        message = sanitize_error_message(
            str(exc),
            fallback=_fallback_for_code(code),
            max_length=max_message_length,
        )
        return ErrorPayload(code=code, message=message)

    if isinstance(exc, ProtocolMessageError):
        code = "INVALID_MESSAGE"
        message = sanitize_error_message(
            str(exc),
            fallback=_fallback_for_code(code),
            max_length=max_message_length,
        )
        return ErrorPayload(code=code, message=message)

    if isinstance(exc, ValueError):
        code = "INVALID_ACTION"
        message = sanitize_error_message(
            str(exc),
            fallback=_fallback_for_code(code),
            max_length=max_message_length,
        )
        return ErrorPayload(code=code, message=message)

    fallback_msg = (
        DEFAULT_ERROR_MESSAGE
        if safe_default_code == DEFAULT_ERROR_CODE
        else _fallback_for_code(safe_default_code)
    )
    message = sanitize_error_message(
        fallback_msg,
        fallback=DEFAULT_ERROR_MESSAGE,
        max_length=max_message_length,
    )
    return ErrorPayload(code=safe_default_code, message=message)


class ErrorResponder:
    """Clean error formatter and unicast ``ERROR`` dispatcher for ``CardyServer``."""

    def __init__(
        self,
        server: CardyServer,
        *,
        default_code: str = DEFAULT_ERROR_CODE,
        max_message_length: int = DEFAULT_MAX_ERROR_MESSAGE_LENGTH,
    ) -> None:
        if server is None or not callable(getattr(server, "send_error", None)):
            raise TypeError("server must provide a callable send_error(conn_id, code, message) method.")
        if (
            isinstance(max_message_length, bool)
            or not isinstance(max_message_length, int)
            or max_message_length <= 0
        ):
            raise ValueError(
                f"max_message_length must be a positive integer, got {max_message_length!r}."
            )

        self._server = server
        self._default_code = sanitize_error_code(default_code, default_code=DEFAULT_ERROR_CODE)
        self._max_message_length = max_message_length

    @property
    def server(self) -> CardyServer:
        """Return the bound ``CardyServer`` instance."""
        return self._server

    @property
    def default_code(self) -> str:
        """Return the default fallback error code for unexpected exceptions."""
        return self._default_code

    @property
    def max_message_length(self) -> int:
        """Return the maximum formatted error message length."""
        return self._max_message_length

    def format_exception(self, exc: BaseException) -> ErrorPayload:
        """Format *exc* using this responder's configured bounds and default code."""
        return format_error(
            exc,
            default_code=self._default_code,
            max_message_length=self._max_message_length,
        )

    def format_pair(self, code: str, message: str) -> ErrorPayload:
        """Sanitize an explicit ``(code, message)`` pair into an ``ErrorPayload``."""
        clean_code = sanitize_error_code(code, default_code=self._default_code)
        clean_message = sanitize_error_message(
            message,
            fallback=_fallback_for_code(clean_code),
            max_length=self._max_message_length,
        )
        return ErrorPayload(code=clean_code, message=clean_message)

    def send_error(self, conn_id: str, code: str, message: str) -> bool:
        """Sanitize and unicast an ``ERROR`` wire message solely to ``conn_id``."""
        if not isinstance(conn_id, str) or not conn_id.strip():
            return False

        payload = self.format_pair(code, message)
        candidates = (
            payload.message,
            _bound_length(payload.message, 64),
            _bound_length(payload.message, 16),
            "Error.",
        )
        seen: set[str] = set()
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            try:
                return bool(self._server.send_error(conn_id, payload.code, candidate))
            except FrameTooLargeError:
                continue
        return False

    def send_exception(self, conn_id: str, exc: BaseException) -> bool:
        """Format *exc* cleanly and unicast an ``ERROR`` message solely to ``conn_id``."""
        is_expected = isinstance(
            exc,
            (EngineError, FramingError, ProtocolMessageError, ValueError),
        )
        if not is_expected:
            logger.warning(
                "Sanitized unexpected %s for connection %s.",
                type(exc).__name__,
                conn_id,
            )

        payload = self.format_exception(exc)
        return self.send_error(conn_id, payload.code, payload.message)

    def __call__(
        self,
        conn: ClientConnection,
        error_or_code: BaseException | str,
        message: str | None = None,
    ) -> None:
        """Deliver an error to *conn* via ``GameSessionRouter``'s ``ErrorNotifier`` hook.

        Supports both ``(conn, code, message)`` (used by ``GameSessionRouter``)
        and ``(conn, exc)`` (direct exception notification).
        """
        if isinstance(error_or_code, BaseException):
            self.send_exception(conn.conn_id, error_or_code)
            return

        self.send_error(
            conn.conn_id,
            error_or_code,
            "" if message is None else message,
        )

    def attach_to_router(self, router: GameSessionRouter) -> None:
        """Register this responder as *router*'s ``error_notifier``."""
        router.set_error_notifier(self)


__all__ = [
    "DEFAULT_ERROR_CODE",
    "DEFAULT_ERROR_MESSAGE",
    "DEFAULT_MAX_ERROR_MESSAGE_LENGTH",
    "ErrorPayload",
    "ErrorResponder",
    "format_error",
    "sanitize_error_code",
    "sanitize_error_message",
]

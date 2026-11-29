"""Windows-safe UTF-8 newline-delimited JSON TCP framing."""

from __future__ import annotations

import json
from typing import Any

DEFAULT_MAX_FRAME_BYTES = 65536
_RECV_CHUNK_SIZE = 4096


class FramingError(Exception):
    """Base exception for wire framing failures."""


class FrameTooLargeError(FramingError):
    """Raised when an outgoing or incoming frame exceeds ``max_bytes``."""


class MalformedFrameError(FramingError, ValueError):
    """Raised when a frame cannot be decoded as valid UTF-8 JSON."""


def encode_frame(obj: Any, *, max_bytes: int = DEFAULT_MAX_FRAME_BYTES) -> bytes:
    """Serialize *obj* to a UTF-8 newline-delimited JSON frame."""
    if max_bytes <= 0:
        raise ValueError(f"max_bytes must be positive, got {max_bytes}.")

    try:
        serialized = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise MalformedFrameError(f"Object is not JSON-serializable: {exc}") from exc

    frame = (serialized + "\n").encode("utf-8")
    if len(frame) > max_bytes:
        raise FrameTooLargeError(
            f"Encoded frame size ({len(frame)} bytes) exceeds max_bytes ({max_bytes})."
        )
    return frame


def send_message(
    sock: Any,
    obj: Any,
    *,
    max_bytes: int = DEFAULT_MAX_FRAME_BYTES,
) -> None:
    """Encode *obj* as UTF-8 newline-delimited JSON and send it via *sock.sendall*."""
    frame = encode_frame(obj, max_bytes=max_bytes)
    sock.sendall(frame)


def _decode_line(line_bytes: bytes) -> Any:
    trimmed = line_bytes.rstrip(b"\r")
    if not trimmed:
        raise MalformedFrameError("Received empty frame.")

    try:
        text = trimmed.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MalformedFrameError(f"Invalid UTF-8 bytes in frame: {exc}") from exc

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedFrameError(f"Invalid JSON in frame: {exc}") from exc


def _extract_frame_from_buffer(buffer: bytearray, max_bytes: int) -> tuple[bool, Any]:
    newline_idx = buffer.find(b"\n")
    if newline_idx == -1:
        if len(buffer) >= max_bytes:
            observed = len(buffer)
            buffer.clear()
            raise FrameTooLargeError(
                f"Incoming incomplete frame ({observed} bytes) exceeds max_bytes ({max_bytes})."
            )
        return False, None

    frame_length = newline_idx + 1
    line_bytes = bytes(buffer[:newline_idx])
    del buffer[:frame_length]

    if frame_length > max_bytes:
        raise FrameTooLargeError(
            f"Incoming frame size ({frame_length} bytes) exceeds max_bytes ({max_bytes})."
        )

    return True, _decode_line(line_bytes)


def recv_message(
    sock: Any,
    buffer: bytearray,
    max_bytes: int = DEFAULT_MAX_FRAME_BYTES,
) -> Any | None:
    """Read and decode the next newline-delimited JSON frame from *sock*.

    Returns ``None`` on clean EOF (socket closed with no partial trailing data).
    Preserves any coalesced subsequent frames inside *buffer*.
    """
    if max_bytes <= 0:
        raise ValueError(f"max_bytes must be positive, got {max_bytes}.")

    while True:
        has_frame, payload = _extract_frame_from_buffer(buffer, max_bytes)
        if has_frame:
            return payload

        chunk = sock.recv(_RECV_CHUNK_SIZE)
        if not chunk:
            if len(buffer) == 0:
                return None
            buffer.clear()
            raise MalformedFrameError("Unexpected EOF with incomplete frame data.")

        buffer.extend(chunk)


class FrameReader:
    """Stateful reader buffering partial and coalesced TCP frames."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_FRAME_BYTES) -> None:
        if max_bytes <= 0:
            raise ValueError(f"max_bytes must be positive, got {max_bytes}.")
        self.max_bytes = max_bytes
        self.buffer = bytearray()

    def feed(self, chunk: bytes) -> None:
        """Append raw bytes received externally into the internal buffer."""
        self.buffer.extend(chunk)

    def pop_message(self) -> Any | None:
        """Decode and return the next complete buffered frame, or ``None`` if incomplete."""
        has_frame, payload = _extract_frame_from_buffer(self.buffer, self.max_bytes)
        return payload if has_frame else None

    def recv_message(self, sock: Any) -> Any | None:
        """Read from *sock* until a complete frame arrives or EOF is reached."""
        return recv_message(sock, self.buffer, max_bytes=self.max_bytes)


__all__ = [
    "DEFAULT_MAX_FRAME_BYTES",
    "FrameReader",
    "FrameTooLargeError",
    "FramingError",
    "MalformedFrameError",
    "encode_frame",
    "recv_message",
    "send_message",
]

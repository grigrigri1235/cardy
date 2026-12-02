"""Unit tests for Windows-safe UTF-8 newline-delimited JSON TCP framing."""

from __future__ import annotations

import socket
from collections import deque

import pytest

from cardy.protocol.framing import (
    FrameReader,
    FrameTooLargeError,
    MalformedFrameError,
    encode_frame,
    recv_message,
    send_message,
)


class _ChunkedSocket:
    """Fake socket returning predetermined byte chunks on recv()."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = deque(chunks)
        self.sent: list[bytes] = []

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def recv(self, _bufsize: int) -> bytes:
        if not self._chunks:
            return b""
        return self._chunks.popleft()


def test_roundtrip_over_real_tcp_sockets(
    tcp_socket_pair: tuple[socket.socket, socket.socket],
) -> None:
    client, server = tcp_socket_pair
    reader = FrameReader()

    msg1 = {"type": "JOIN", "payload": {"username": "שלום-Alice-🃏"}}
    msg2 = {"type": "PLAY_CARD", "payload": {"card_id": "c-0-1"}}

    send_message(client, msg1)
    send_message(client, msg2)
    client.shutdown(socket.SHUT_WR)

    assert reader.recv_message(server) == msg1
    assert reader.recv_message(server) == msg2
    assert reader.recv_message(server) is None


def test_partial_reads_including_split_multibyte_utf8() -> None:
    payload = {"type": "WELCOME", "payload": {"username": "אליס-♠"}}
    raw = encode_frame(payload)
    # Feed 1 byte at a time so multi-byte UTF-8 sequences are split across recv() calls
    sock = _ChunkedSocket([bytes([b]) for b in raw])
    buf = bytearray()

    assert recv_message(sock, buf) == payload
    assert recv_message(sock, buf) is None


def test_coalesced_frames_in_single_recv() -> None:
    m1 = {"type": "JOIN", "payload": {"username": "p1"}}
    m2 = {"type": "START_GAME", "payload": {}}
    m3 = {"type": "LEAVE", "payload": {}}
    combined = encode_frame(m1) + encode_frame(m2) + encode_frame(m3)

    sock = _ChunkedSocket([combined])
    reader = FrameReader()

    assert reader.recv_message(sock) == m1
    assert reader.recv_message(sock) == m2
    assert reader.recv_message(sock) == m3
    assert reader.recv_message(sock) is None


def test_crlf_line_ending_is_tolerated() -> None:
    sock = _ChunkedSocket([b'{"type":"LEAVE","payload":{}}\r\n'])
    reader = FrameReader()
    assert reader.recv_message(sock) == {"type": "LEAVE", "payload": {}}


def test_clean_eof_returns_none() -> None:
    sock = _ChunkedSocket([])
    buf = bytearray()
    assert recv_message(sock, buf) is None


def test_incomplete_frame_at_eof_raises_malformed() -> None:
    sock = _ChunkedSocket([b'{"type":"JOIN"'])
    reader = FrameReader()
    with pytest.raises(MalformedFrameError, match="Unexpected EOF"):
        reader.recv_message(sock)


def test_send_message_exceeding_max_bytes_raises() -> None:
    sock = _ChunkedSocket([])
    with pytest.raises(FrameTooLargeError):
        send_message(sock, {"type": "JOIN", "payload": {"username": "x" * 50}}, max_bytes=32)
    assert sock.sent == []


def test_recv_message_exceeding_max_bytes_raises_on_newline_frame() -> None:
    frame = encode_frame({"type": "JOIN", "payload": {"username": "x" * 50}})
    sock = _ChunkedSocket([frame])
    reader = FrameReader(max_bytes=32)
    with pytest.raises(FrameTooLargeError):
        reader.recv_message(sock)


def test_recv_message_exceeding_max_bytes_raises_before_newline() -> None:
    sock = _ChunkedSocket([b"a" * 40, b"b" * 40 + b"\n"])
    reader = FrameReader(max_bytes=32)
    with pytest.raises(FrameTooLargeError):
        reader.recv_message(sock)


def test_invalid_utf8_raises_malformed_frame_error() -> None:
    sock = _ChunkedSocket([b"\xff\xfe\xfd\n"])
    reader = FrameReader()
    with pytest.raises(MalformedFrameError, match="Invalid UTF-8"):
        reader.recv_message(sock)


def test_invalid_json_raises_malformed_frame_error() -> None:
    sock = _ChunkedSocket([b"{broken json\n"])
    reader = FrameReader()
    with pytest.raises(MalformedFrameError, match="Invalid JSON"):
        reader.recv_message(sock)


def test_empty_line_raises_malformed_frame_error() -> None:
    sock = _ChunkedSocket([b"\n"])
    reader = FrameReader()
    with pytest.raises(MalformedFrameError, match="empty frame"):
        reader.recv_message(sock)

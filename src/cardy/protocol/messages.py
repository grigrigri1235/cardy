"""Wire protocol message types and envelope helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any


class MessageType(str, Enum):
    """Supported client-server wire protocol message types.

    ``ACTION`` (client -> server) is the unified play/pass message::

        {"type": "ACTION", "payload": {"action_type": "play",
                                       "payload": {"card_ids": ["card-001"]}}}
        {"type": "ACTION", "payload": {"action_type": "pass", "payload": {}}}

    A client-sent ``player_id`` is ignored. ``STATE_UPDATE`` carries
    ``"last_action"`` (``null`` or ``{"player_id", "username", "action_type",
    "cards": [card dicts]}``) and per-player ``"has_passed"`` (bool).

    ``PLAY_CARD`` is deprecated in favour of ``ACTION`` but still accepted.
    """

    # Client -> Server
    JOIN = "JOIN"
    START_GAME = "START_GAME"
    PLAY_CARD = "PLAY_CARD"  # DEPRECATED — remove in S3-G1 (use ACTION)
    ACTION = "ACTION"
    LEAVE = "LEAVE"

    # Server -> Client
    WELCOME = "WELCOME"
    LOBBY_UPDATE = "LOBBY_UPDATE"
    STATE_UPDATE = "STATE_UPDATE"
    ERROR = "ERROR"
    GAME_OVER = "GAME_OVER"


STATE_FIELD_LAST_ACTION = "last_action"
STATE_FIELD_PUBLIC_STATE = "public_state"
STATE_FIELD_PENDING_CHOICE = "pending_choice"
STATE_FIELD_ZONES = "zones"
PLAYER_FIELD_TAGS = "tags"
YOU_FIELD_AVAILABLE_ACTIONS = "available_actions"
# DEPRECATED — remove in S3-G1
PLAYER_FIELD_HAS_PASSED = "has_passed"


class ProtocolMessageError(ValueError):
    """Raised when a wire message envelope fails validation."""


@dataclass(frozen=True, slots=True)
class WireMessage:
    """Validated wire protocol envelope."""

    type: MessageType
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Convert the envelope back into a JSON-serializable dict."""
        return {"type": self.type.value, "payload": dict(self.payload)}


def _coerce_message_type(msg_type: Any) -> MessageType:
    if isinstance(msg_type, MessageType):
        return msg_type
    if not isinstance(msg_type, str):
        raise ProtocolMessageError(
            f"Message 'type' must be a string or MessageType, got {type(msg_type).__name__}."
        )
    try:
        return MessageType(msg_type)
    except ValueError as exc:
        raise ProtocolMessageError(f"Unknown message type: {msg_type!r}.") from exc


def make_message(
    msg_type: MessageType | str,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a wire protocol message envelope dict."""
    resolved_type = _coerce_message_type(msg_type)
    if payload is None:
        resolved_payload: dict[str, Any] = {}
    elif isinstance(payload, Mapping):
        resolved_payload = dict(payload)
    else:
        raise ProtocolMessageError(
            f"Message 'payload' must be a mapping or None, got {type(payload).__name__}."
        )

    return {
        "type": resolved_type.value,
        "payload": resolved_payload,
    }


def parse_message(data: Any) -> WireMessage:
    """Validate and parse a decoded JSON object into a ``WireMessage``."""
    if not isinstance(data, Mapping):
        raise ProtocolMessageError(
            f"Message envelope must be a JSON object/mapping, got {type(data).__name__}."
        )

    if "type" not in data:
        raise ProtocolMessageError("Message envelope missing required field 'type'.")
    if "payload" not in data:
        raise ProtocolMessageError("Message envelope missing required field 'payload'.")

    resolved_type = _coerce_message_type(data["type"])

    raw_payload = data["payload"]
    if not isinstance(raw_payload, Mapping):
        raise ProtocolMessageError(
            f"Message 'payload' must be a JSON object/mapping, got {type(raw_payload).__name__}."
        )

    return WireMessage(type=resolved_type, payload=dict(raw_payload))


__all__ = [
    "PLAYER_FIELD_HAS_PASSED",
    "PLAYER_FIELD_TAGS",
    "STATE_FIELD_LAST_ACTION",
    "STATE_FIELD_PENDING_CHOICE",
    "STATE_FIELD_PUBLIC_STATE",
    "STATE_FIELD_ZONES",
    "YOU_FIELD_AVAILABLE_ACTIONS",
    "MessageType",
    "ProtocolMessageError",
    "WireMessage",
    "make_message",
    "parse_message",
]

"""Unit tests for wire protocol MessageType and envelope helpers."""

from __future__ import annotations

from typing import Any

import pytest

from cardy.protocol.messages import (
    PLAYER_FIELD_HAS_PASSED,
    STATE_FIELD_LAST_ACTION,
    MessageType,
    ProtocolMessageError,
    WireMessage,
    make_message,
    parse_message,
)


@pytest.mark.parametrize(
    "msg_type,expected_str",
    [
        (MessageType.JOIN, "JOIN"),
        (MessageType.START_GAME, "START_GAME"),
        (MessageType.PLAY_CARD, "PLAY_CARD"),
        (MessageType.ACTION, "ACTION"),
        (MessageType.LEAVE, "LEAVE"),
        (MessageType.WELCOME, "WELCOME"),
        (MessageType.LOBBY_UPDATE, "LOBBY_UPDATE"),
        (MessageType.STATE_UPDATE, "STATE_UPDATE"),
        (MessageType.ERROR, "ERROR"),
        (MessageType.GAME_OVER, "GAME_OVER"),
    ],
)
def test_make_and_parse_all_message_types(
    msg_type: MessageType, expected_str: str
) -> None:
    raw = make_message(msg_type, {"sample": 1})
    assert raw == {"type": expected_str, "payload": {"sample": 1}}

    parsed = parse_message(raw)
    assert isinstance(parsed, WireMessage)
    assert parsed.type is msg_type
    assert parsed.payload == {"sample": 1}
    assert parsed.to_dict() == raw


def test_make_message_accepts_string_type_and_none_payload() -> None:
    msg = make_message("START_GAME")
    assert msg == {"type": "START_GAME", "payload": {}}
    parsed = parse_message(msg)
    assert parsed.type is MessageType.START_GAME
    assert parsed.payload == {}


def test_make_message_rejects_unknown_type() -> None:
    with pytest.raises(ProtocolMessageError, match="Unknown message type"):
        make_message("UNKNOWN_COMMAND", {})


def test_make_message_rejects_non_mapping_payload() -> None:
    with pytest.raises(ProtocolMessageError, match="payload"):
        make_message(MessageType.JOIN, ["not", "a", "dict"])  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_envelope", [None, [], "JOIN", 42])
def test_parse_message_rejects_non_mapping(bad_envelope: Any) -> None:
    with pytest.raises(ProtocolMessageError, match="mapping"):
        parse_message(bad_envelope)


def test_parse_message_rejects_missing_type() -> None:
    with pytest.raises(ProtocolMessageError, match="type"):
        parse_message({"payload": {}})


def test_parse_message_rejects_missing_payload() -> None:
    with pytest.raises(ProtocolMessageError, match="payload"):
        parse_message({"type": "JOIN"})


def test_parse_message_rejects_invalid_type() -> None:
    with pytest.raises(ProtocolMessageError, match="Unknown message type"):
        parse_message({"type": "BOGUS", "payload": {}})


def test_parse_message_rejects_non_string_type() -> None:
    with pytest.raises(ProtocolMessageError, match="type"):
        parse_message({"type": 123, "payload": {}})


def test_parse_message_rejects_non_mapping_payload() -> None:
    with pytest.raises(ProtocolMessageError, match="payload"):
        parse_message({"type": "JOIN", "payload": "alice"})


def test_action_message_round_trip_play_and_pass() -> None:
    play = make_message(
        "ACTION",
        {"action_type": "play", "payload": {"card_ids": ["card-001"]}},
    )
    parsed = parse_message(play)
    assert parsed.type is MessageType.ACTION
    assert parsed.payload["payload"] == {"card_ids": ["card-001"]}

    passed = parse_message(
        make_message(MessageType.ACTION, {"action_type": "pass", "payload": {}})
    )
    assert passed.type is MessageType.ACTION
    assert passed.payload == {"action_type": "pass", "payload": {}}


def test_play_card_still_supported() -> None:
    parsed = parse_message(make_message("PLAY_CARD", {"card_id": "card-001"}))
    assert parsed.type is MessageType.PLAY_CARD


def test_state_update_field_name_constants() -> None:
    assert STATE_FIELD_LAST_ACTION == "last_action"
    assert PLAYER_FIELD_HAS_PASSED == "has_passed"

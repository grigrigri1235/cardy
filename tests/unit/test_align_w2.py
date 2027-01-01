"""The console reads the new state message (W2)."""

from __future__ import annotations

from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.events import run_table_session
from cardy.ui.table_screen import format_table_screen


def _card(card_id, short):
    return {"card_id": card_id, "display": {"short_label": short, "badge_pills": []}}


def _action(action_type, label, kind, count, ids=()):
    return {
        "action_type": action_type,
        "label": label,
        "kind": kind,
        "min_cards": count,
        "max_cards": count,
        "playable_card_ids": list(ids),
        "params_schema": None,
    }


def _zone(zone_id, label, count, top=None):
    return {"zone_id": zone_id, "label": label, "count": count,
            "top_card": top, "cards": []}


def _state():
    return {
        "phase": "PLAYING",
        "active_player_id": "player-1",
        "you": {
            "player_id": "player-1",
            "username": "Alice",
            "hand": [_card("c1", "R:STOP")],
            "available_actions": [
                _action("draw", "Draw Card", "simple", None),
                _action("play", "Play Card", "card_selection", 1, ["c1"]),
            ],
        },
        "players": [],
        "zones": [
            None,
            {"label": "No id", "count": 1},
            _zone("draw_pile", "Draw Pile", 85),
            _zone("table_pile", "Table Pile", 3, _card("c5", "R:5")),
            _zone("side", "Side\x1b Pile", 2),
        ],
        "public_state": {
            "draw_pile_count": 85,
            "turn_direction": 1,
            "fields": [
                {"key": "a", "label": "Active Color", "value": "red"},
                {"key": "b", "label": "Round Holder", "value": None},
                "junk",
            ],
        },
        "last_action": {"username": "Bob", "action_type": "play",
                        "summary": "played", "cards": [_card("c5", "R:STOP")]},
    }


def test_screen_shows_zones_fields_and_last_action():
    lines = format_table_screen(_state()).splitlines()
    assert "Table Pile: 3 card(s) | Top Card: R:5" in lines
    assert "Draw Pile: 85 card(s)" in lines
    assert "Side Pile: 2 card(s)" in lines
    assert "Active Color: red" in lines
    assert "Last Action: Bob played R:STOP" in lines
    assert not any("Round Holder" in line or "No id" in line for line in lines)


def test_last_action_without_summary_uses_the_action_type():
    payload = _state()
    payload["last_action"] = {"username": "Bob", "action_type": "draw", "summary": ""}
    assert "Last Action: Bob draw" in format_table_screen(payload).splitlines()


class _Client:
    player_id = "player-1"
    is_connected = True

    def __init__(self):
        self.sent = []

    def send_action(self, action_type, payload=None):
        self.sent.append((action_type, payload))

    def receive(self, timeout=None):
        return WireMessage(MessageType.GAME_OVER, {"reason": "done"})

    def poll_messages(self):
        return []


def _play(*answers):
    client = _Client()
    replies = iter(answers)
    run_table_session(
        client,
        input_fn=lambda prompt: next(replies),
        output_fn=lambda text: None,
        initial_state=_state(),
    )
    return client.sent


def test_simple_action_with_null_counts_is_sent():
    assert _play("draw") == [("draw", {})]


def test_card_number_and_action_name_play_a_card():
    assert _play("1") == [("play", {"card_ids": ["c1"]})]
    assert _play("play", "1") == [("play", {"card_ids": ["c1"]})]

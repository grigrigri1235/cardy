"""Unit tests for the minimal Windows console table screen (#32, #138)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GameAction, GamePhase
from cardy.engine.adapter import make_engine
from cardy.networking.serializer import serialize_game_over, serialize_state_for_player
from cardy.ui.table_screen import (
    format_card_label,
    extract_hand_card_ids,
    extract_hand_labels,
    is_ambiguous_card_label,
    format_error_notice,
    format_game_over_notice,
    format_table_screen,
    is_local_players_turn,
    render_table_screen,
    resolve_card_selection,
)
from tests.doubles.fake_engine import (
    FakeCard,
    FakeGameEngine,
    FakeGameState,
    FakeHand,
    FakePlayer,
    FakeTable,
)

_CONFIGS = Path(__file__).resolve().parents[2] / "configs"


def _zone(
    zone_id: str,
    label: str,
    count: int,
    *,
    layout: str = "stack",
    top_card: Any = None,
) -> dict[str, Any]:
    return {
        "zone_id": zone_id,
        "label": label,
        "layout": layout,
        "count": count,
        "top_card": top_card,
        "cards": [],
    }


def _field(key: str, label: str, value: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "value": value}


def _simple(action_type: str, label: str) -> dict[str, Any]:
    return {
        "action_type": action_type,
        "kind": "simple",
        "label": label,
        "style": "secondary",
        "min_cards": None,
        "max_cards": None,
        "playable_card_ids": [],
        "params_schema": None,
        "choice_id": None,
        "options": [],
    }


def _set_top_card(payload: dict[str, Any], card: Any) -> None:
    payload["table"]["top_card"] = card
    for zone in payload["zones"]:
        if zone["zone_id"] == "table_pile":
            zone["top_card"] = card


def _sample_state_payload(
    *,
    phase: str = "PLAYING",
    local_id: str = "p1",
    local_name: str = "Alice",
    hand_ids: list[str] | None = None,
    active_player_id: str | None = "p1",
    winner_id: str | None = None,
    top_card_id: str | None = "c0",
    table_count: int = 1,
) -> dict[str, Any]:
    resolved_hand = ["a1", "a2"] if hand_ids is None else hand_ids
    return {
        "phase": phase,
        "you": {
            "player_id": local_id,
            "username": local_name,
            "hand": [{"card_id": cid} for cid in resolved_hand],
        },
        "players": [
            {
                "player_id": "p1",
                "username": "Alice",
                "card_count": len(resolved_hand) if local_id == "p1" else 2,
                "is_active": active_player_id == "p1",
            },
            {
                "player_id": "p2",
                "username": "Bob",
                "card_count": len(resolved_hand) if local_id == "p2" else 3,
                "is_active": active_player_id == "p2",
            },
            {
                "player_id": "p3",
                "username": "Carol",
                "card_count": len(resolved_hand) if local_id == "p3" else 1,
                "is_active": active_player_id == "p3",
            },
        ],
        "active_player_id": active_player_id,
        "winner_id": winner_id,
        "table": {
            "cards": [{"card_id": top_card_id}] if top_card_id is not None else [],
            "top_card": {"card_id": top_card_id} if top_card_id is not None else None,
            "count": table_count,
        },
        "zones": [
            _zone(
                "table_pile",
                "Table Pile",
                table_count,
                top_card={"card_id": top_card_id} if top_card_id is not None else None,
            )
        ],
    }


def test_is_local_players_turn_cases() -> None:
    own_turn = _sample_state_payload(local_id="p1", active_player_id="p1")
    assert is_local_players_turn(own_turn) is True
    assert is_local_players_turn(own_turn, local_player_id="p1") is True
    assert is_local_players_turn(own_turn, local_player_id="p2") is False

    opp_turn = _sample_state_payload(local_id="p1", active_player_id="p2")
    assert is_local_players_turn(opp_turn) is False
    assert is_local_players_turn(opp_turn, local_player_id="p2") is True

    no_active = _sample_state_payload(local_id="p1", active_player_id=None)
    assert is_local_players_turn(no_active) is False

    finished = _sample_state_payload(phase="FINISHED", local_id="p1", active_player_id="p1")
    assert is_local_players_turn(finished) is False

    lobby = _sample_state_payload(phase="LOBBY", local_id="p1", active_player_id="p1")
    assert is_local_players_turn(lobby) is False

    assert is_local_players_turn({}, local_player_id=None) is False
    assert is_local_players_turn({"active_player_id": "p1"}, local_player_id="") is False


def test_format_table_screen_own_turn_multi_opponent_and_hand() -> None:
    payload = _sample_state_payload(
        local_id="p1",
        local_name="Alice",
        hand_ids=["c-red-5", "c-blue-9"],
        active_player_id="p1",
        top_card_id="c-top-7",
        table_count=4,
    )

    rendered = format_table_screen(payload)

    assert "Player: Alice (p1) | Phase: PLAYING" in rendered
    assert ">>> YOUR TURN <<<" in rendered
    assert "Table Pile: 4 card(s) | Top Card: c-top-7" in rendered
    assert "Bob (p2): 3 card(s)" in rendered
    assert "Carol (p3): 1 card(s)" in rendered
    assert "Alice (p1): 2 card(s)" not in rendered
    assert "[ACTIVE]" not in rendered
    assert "Your Hand (2):" in rendered
    assert "  1. c-red-5" in rendered
    assert "  2. c-blue-9" in rendered


def test_format_table_screen_opponent_turn_marks_active_opponent() -> None:
    payload = _sample_state_payload(
        local_id="p1",
        local_name="Alice",
        hand_ids=["a1"],
        active_player_id="p2",
        top_card_id="c-prev",
        table_count=2,
    )

    rendered = format_table_screen(payload)

    assert ">>> YOUR TURN <<<" not in rendered
    assert "Turn: Bob (p2) - waiting..." in rendered
    assert "Bob (p2): 3 card(s) [ACTIVE]" in rendered
    assert "Carol (p3): 1 card(s)" in rendered
    assert "Carol (p3): 1 card(s) [ACTIVE]" not in rendered


def test_format_table_screen_handles_empty_hand_empty_pile_and_none_active() -> None:
    payload = _sample_state_payload(
        phase="PLAYING",
        local_id="p1",
        local_name="Alice",
        hand_ids=[],
        active_player_id=None,
        top_card_id=None,
        table_count=0,
    )

    rendered = format_table_screen(payload)

    assert "Turn: (none) - waiting..." in rendered
    assert "Table Pile: 0 card(s) | Top Card: (empty)" in rendered
    assert "Your Hand (0):" in rendered
    assert "  (empty hand)" in rendered


def test_format_table_screen_handles_missing_optional_fields_gracefully() -> None:
    minimal_rendered = format_table_screen({})
    assert "Player: You | Phase: UNKNOWN" in minimal_rendered
    assert "Turn: (none) - waiting..." in minimal_rendered
    assert "Table Pile: 0 card(s) | Top Card: (empty)" in minimal_rendered
    assert "Opponents:\n  (none)" in minimal_rendered
    assert "Your Hand (0):\n  (empty hand)" in minimal_rendered

    # Missing table.count falls back to len(table.cards)
    fallback_count_payload = {
        "phase": "PLAYING",
        "you": {"player_id": "p1", "username": "Alice", "hand": []},
        "players": [],
        "active_player_id": "p9",
        "table": {"cards": [{"card_id": "c1"}, {"card_id": "c2"}], "top_card": {"card_id": "c2"}},
    }
    rendered_fallback = format_table_screen(fallback_count_payload)
    assert "Turn: p9 - waiting..." in rendered_fallback
    assert "Table Pile: 2 card(s) | Top Card: c2" in rendered_fallback

    # Finished phase in table screen shows winner
    finished_payload = _sample_state_payload(
        phase="FINISHED",
        local_id="p1",
        hand_ids=[],
        active_player_id=None,
        winner_id="p2",
    )
    rendered_finished = format_table_screen(finished_payload)
    assert "Game finished - Winner: Bob (p2)" in rendered_finished


def test_render_table_screen_invokes_output_fn_and_returns_text() -> None:
    payload = _sample_state_payload(local_id="p1", active_player_id="p1")
    captured: list[str] = []

    returned = render_table_screen(payload, output_fn=captured.append)

    assert len(captured) == 1
    assert captured[0] == returned
    assert ">>> YOUR TURN <<<" in returned


def test_extract_hand_card_ids() -> None:
    payload = _sample_state_payload(hand_ids=["x1", "x2", "x3"])
    assert extract_hand_card_ids(payload) == ["x1", "x2", "x3"]

    assert extract_hand_card_ids({"you": {"hand": []}}) == []
    assert extract_hand_card_ids({"you": {"hand": [{"card_id": "a"}, {"bad": 1}, {"card_id": ""}]}}) == ["a"]
    assert extract_hand_card_ids({"you": {"hand": "not-a-list"}}) == []
    assert extract_hand_card_ids({}) == []


def test_resolve_card_selection_supports_1_based_index_and_exact_id() -> None:
    hand = ["c-alpha", "c-beta", "10"]

    assert resolve_card_selection("1", hand) == "c-alpha"
    assert resolve_card_selection(" 2 ", hand) == "c-beta"
    assert resolve_card_selection("3", hand) == "10"
    assert resolve_card_selection("c-beta", hand) == "c-beta"
    assert resolve_card_selection(" c-alpha ", hand) == "c-alpha"
    # Out-of-range numeric index falls back to exact card_id match when present
    assert resolve_card_selection("10", hand) == "10"

    # Invalid selections
    assert resolve_card_selection("0", hand) is None
    assert resolve_card_selection("4", hand) is None
    assert resolve_card_selection("-1", hand) is None
    assert resolve_card_selection("C-ALPHA", hand) is None  # case-sensitive exact ID
    assert resolve_card_selection("", hand) is None
    assert resolve_card_selection("   ", hand) is None
    assert resolve_card_selection("²", hand) is None
    assert resolve_card_selection("1", []) is None


def test_format_error_notice() -> None:
    notice = format_error_notice(
        {"code": "OUT_OF_TURN", "message": "It is not your turn."}
    )
    assert notice == "[ERROR:OUT_OF_TURN] It is not your turn."

    fallback_notice = format_error_notice({})
    assert fallback_notice == "[ERROR:ERROR] An unknown error occurred."


def test_format_game_over_notice_variants() -> None:
    win_payload = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "p1",
        "winner_username": "Alice",
    }
    you_win = format_game_over_notice(win_payload, local_player_id="p1")
    assert "GAME OVER" in you_win
    assert "YOU WIN! (Alice (p1))" in you_win
    assert "Reason: empty_hand" in you_win

    opp_win = format_game_over_notice(win_payload, local_player_id="p2")
    assert "YOU WIN" not in opp_win
    assert "Winner is Alice (p1)." in opp_win
    assert "Reason: empty_hand" in opp_win

    no_local_id = format_game_over_notice(
        {"phase": "FINISHED", "reason": "forfeit", "winner_id": "p2", "winner_username": None}
    )
    assert "Winner is p2." in no_local_id
    assert "Reason: forfeit" in no_local_id

    draw_notice = format_game_over_notice(
        {
            "phase": "FINISHED",
            "reason": "insufficient_players",
            "winner_id": None,
            "winner_username": None,
        },
        local_player_id="p1",
    )
    assert "Draw - no winner." in draw_notice
    assert "Reason: insufficient_players" in draw_notice


def test_integration_with_real_serializer_and_fake_game_state() -> None:
    engine = FakeGameEngine(
        hands={
            "p1": ["alice-c1", "alice-c2"],
            "p2": ["bob-secret-1", "bob-secret-2"],
            "p3": ["carol-secret-1"],
        }
    )
    initial_state = engine.start_game([("p1", "Alice"), ("p2", "Bob"), ("p3", "Carol")])

    # Turn 1: Alice is active, empty table
    p1_payload = serialize_state_for_player(initial_state, "p1")
    p2_payload = serialize_state_for_player(initial_state, "p2")

    p1_screen = format_table_screen(p1_payload)
    assert ">>> YOUR TURN <<<" in p1_screen
    assert "Table Pile: 0 card(s) | Top Card: (empty)" in p1_screen
    assert "1. alice-c1" in p1_screen
    assert "2. alice-c2" in p1_screen
    assert "Bob (p2): 2 card(s)" in p1_screen
    assert "Carol (p3): 1 card(s)" in p1_screen
    assert "bob-secret-1" not in p1_screen
    assert "carol-secret-1" not in p1_screen

    p2_screen = format_table_screen(p2_payload)
    assert "Turn: Alice (p1) - waiting..." in p2_screen
    assert "Alice (p1): 2 card(s) [ACTIVE]" in p2_screen
    assert "1. bob-secret-1" in p2_screen
    assert "alice-c1" not in p2_screen

    # Alice selects card #1 via resolve_card_selection and plays it
    selected_card = resolve_card_selection("1", extract_hand_card_ids(p1_payload))
    assert selected_card == "alice-c1"
    after_alice = engine.handle_action(GameAction("p1", "play", {"card_ids": [selected_card]}))

    # Turn 2: Bob is now active, alice-c1 is on top of table
    p2_after_payload = serialize_state_for_player(after_alice.state, "p2")
    p2_after_screen = format_table_screen(p2_after_payload)
    assert is_local_players_turn(p2_after_payload) is True
    assert ">>> YOUR TURN <<<" in p2_after_screen
    assert "Table Pile: 1 card(s) | Top Card: alice-c1" in p2_after_screen
    assert "Alice (p1): 1 card(s)" in p2_after_screen

    # Finish game via FakeGameState + serialize_game_over
    finished_state = FakeGameState(
        phase=GamePhase.FINISHED,
        players=(
            FakePlayer("p1", "Alice", FakeHand([])),
            FakePlayer("p2", "Bob", FakeHand([FakeCard("bob-secret-1")])),
        ),
        table=FakeTable([FakeCard("alice-c1"), FakeCard("alice-c2")]),
        active_player_id=None,
        winner_id="p1",
    )
    game_over_payload = serialize_game_over(
        EngineResult(
            state=finished_state,
            game_over=True,
            winner_id="p1",
            reason="empty_hand",
        )
    )
    notice = format_game_over_notice(game_over_payload, local_player_id="p1")
    assert "YOU WIN! (Alice (p1))" in notice
    assert "Reason: empty_hand" in notice


def _card(card_id: str, label: str, *badges: str) -> dict[str, Any]:
    return {
        "card_id": card_id,
        "attributes": {"anything": "x"},
        "display": {"short_label": label, "badge_pills": list(badges)},
    }


def test_format_card_label_reads_display_and_falls_back() -> None:
    assert format_card_label(_card("c1", "K\u2660")) == "K\u2660"
    assert format_card_label({"card_id": "c2", "display": {"short_label": ""}}) == "c2"
    assert format_card_label({"card_id": "c3", "attributes": {"a": "b"}}) == "c3"
    assert format_card_label({}) == "(empty)"
    assert format_card_label("bare") == "bare"


def test_cards_show_display_labels_and_badges() -> None:
    payload = _sample_state_payload(hand_ids=["c1", "c2"])
    payload["you"]["hand"] = [_card("c1", "Red 5"), _card("c2", "Wild", "+4", "ANY")]
    _set_top_card(payload, _card("c9", "Blue 3", "STOP"))

    rendered = format_table_screen(payload)

    assert "  1. Red 5\n" in rendered
    assert "  2. Wild [+4] [ANY]" in rendered
    assert "Top Card: Blue 3 [STOP]" in rendered
    assert extract_hand_labels(payload) == ["Red 5", "Wild"]
    assert resolve_card_selection("wild", ["c1", "c2"], extract_hand_labels(payload)) == "c2"


def test_player_tags_are_shown_upper_case_in_order() -> None:
    payload = _sample_state_payload(active_player_id="p2")
    payload["players"][0]["tags"] = ["dealer"]
    payload["players"][1]["tags"] = ["sat_out", "uno"]

    rendered = format_table_screen(payload)

    assert "  - Bob (p2): 3 card(s) [ACTIVE] [SAT OUT] [UNO]" in rendered
    assert "Player: Alice (p1) | Phase: PLAYING [DEALER]" in rendered


def test_last_action_line_uses_summary_and_card_labels() -> None:
    payload = _sample_state_payload()
    payload["last_action"] = {
        "player_id": "p2",
        "username": "Bob",
        "action_type": "play",
        "summary": "played",
        "cards": [_card("c1", "K\u2660"), _card("c2", "Q\u2660")],
        "details": {},
    }
    assert "Last Action: Bob played K\u2660, Q\u2660\n" in format_table_screen(payload)

    payload["last_action"].update(action_type="draw", summary="drew a card", cards=[])
    assert "Last Action: Bob drew a card\n" in format_table_screen(payload)

    payload["last_action"] = {"player_id": "p2", "action_type": "knock", "summary": ""}
    assert "Last Action: Bob knock\n" in format_table_screen(payload)


def test_zones_public_state_and_actions() -> None:
    payload = _sample_state_payload()
    payload["zones"] = [
        _zone("draw_pile", "Draw Pile", 12, layout="facedown"),
        _zone("table_pile", "Table Pile", 7, top_card=_card("t", "Seven")),
        _zone("market_row", "Bazaar", 3, layout="grid"),
    ]
    payload["public_state"] = {
        "draw_pile_count": 12,
        "turn_direction": -1,
        "fields": [
            _field("active_colour", "Active Colour", "red"),
            _field("penalty", "Cards Owed", 0),
            _field("unset", "Not Yet Set", None),
        ],
    }
    payload["you"]["available_actions"] = [
        _simple("play", "Play"),
        _simple("draw", "Draw a card"),
    ]

    rendered = format_table_screen(payload)

    assert (
        "Table Pile: 7 card(s) | Top Card: Seven\n"
        "Draw Pile: 12 card(s)\n"
        "Bazaar: 3 card(s)\n"
        "Direction: <-\n"
        "Active Colour: red\n"
        "Cards Owed: 0\n"
    ) in rendered
    assert "Not Yet Set" not in rendered
    assert "Actions:\n  play - Play\n  draw - Draw a card" in rendered


def test_malformed_zones_fields_and_actions_are_skipped() -> None:
    payload = _sample_state_payload()
    payload["zones"] = [
        None,
        "junk_zone",
        7,
        {},
        {"zone_id": "no_count", "label": "Countless"},
        _zone("table_pile", "Table Pile", 2),
        _zone("market_row", "Bazaar", 3),
    ]
    payload["public_state"] = {
        "turn_direction": 1,
        "fields": [
            None,
            "junk_field",
            7,
            {},
            {"key": "no_value", "label": "Valueless"},
            _field("mood", "Mood", "grim"),
        ],
    }
    payload["you"]["available_actions"] = [
        None,
        "junk_action",
        {},
        _simple("hum", "Hum"),
    ]

    rendered = format_table_screen(payload)

    for kept in ("Table Pile: 2 card(s)", "Bazaar: 3 card(s)", "Mood: grim"):
        assert f"\n{kept}" in rendered
    assert "Actions:\n  hum - Hum\n=" in rendered
    for skipped in ("junk", "Countless", "Valueless", "no_value", "None"):
        assert skipped not in rendered


@pytest.mark.parametrize("wrong", [None, "junk", 7, {"junk": {"count": 1}}])
def test_zones_and_fields_that_are_no_list_are_ignored(wrong: Any) -> None:
    payload = _sample_state_payload(table_count=4)
    payload["zones"] = wrong
    payload["public_state"] = {"turn_direction": 1, "fields": wrong}

    rendered = format_table_screen(payload)

    assert "Table Pile: 4 card(s)" in rendered
    assert "Direction: ->\nOpponents:" in rendered
    assert "junk" not in rendered.lower()


def test_optional_parts_are_left_out_when_missing() -> None:
    rendered = format_table_screen(_sample_state_payload())
    for absent in ("Draw Pile", "Direction", "Actions:"):
        assert absent not in rendered


def test_open_choice_for_the_local_player_and_for_others() -> None:
    payload = _sample_state_payload(active_player_id="p1")
    payload["pending_choice"] = {
        "choice_id": "c",
        "player_id": "p2",
        "prompt": "Pick one",
        "options": [],
    }
    assert is_local_players_turn(payload) is False
    rendered = format_table_screen(payload)
    assert "Waiting for Bob: Pick one" in rendered
    assert ">>> YOUR TURN <<<" not in rendered

    payload["pending_choice"]["player_id"] = "p1"
    payload["pending_choice"]["options"] = [
        {"value": "a", "label": "Apple"},
        {"value": "b", "label": "Banana"},
    ]
    assert is_local_players_turn(payload) is True
    assert "Pick one\n  1. Apple\n  2. Banana" in format_table_screen(payload)


def test_control_codes_from_the_message_never_reach_the_terminal() -> None:
    bad = "x\x1b[2J\x07\x9b\u202e\r\ny\ud800"
    payload = _sample_state_payload(phase=bad, hand_ids=["c1"])
    payload["you"].update(username=bad, hand=[_card(bad, bad, bad)])
    payload["you"]["available_actions"] = [_simple(bad, bad)]
    payload["players"][1].update(username=bad, player_id=bad, tags=[bad])
    _set_top_card(payload, {"card_id": bad})
    payload["zones"].append(_zone(bad, bad, 1))
    payload["public_state"] = {"turn_direction": 1, "fields": [_field(bad, bad, bad)]}
    payload["last_action"] = {"username": bad, "summary": bad, "cards": [bad]}
    payload["pending_choice"] = {
        "player_id": "p1",
        "prompt": bad,
        "options": [{"value": "v", "label": bad}],
    }

    texts = [
        format_table_screen(payload),
        format_card_label(_card("c", bad)),
        format_error_notice({"code": bad, "message": bad}),
        format_game_over_notice(
            {"winner_id": bad, "winner_username": bad, "reason": bad}
        ),
    ]

    for text in texts:
        assert not re.search("[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e\ud800]", text)


def test_long_card_labels_are_shown_whole_and_can_be_typed() -> None:
    stem = "Draw two cards and then give one of them to the player on your "
    labels = [stem + "LEFT", stem + "RIGHT"]
    payload = _sample_state_payload(hand_ids=["c1", "c2"])
    payload["you"]["hand"] = [_card("c1", labels[0]), _card("c2", labels[1])]

    rendered = format_table_screen(payload)

    assert f"\n  1. {labels[0]}\n  2. {labels[1]}\n" in rendered
    shown = extract_hand_labels(payload)
    assert resolve_card_selection(labels[1], ["c1", "c2"], shown) == "c2"


def test_long_player_name_is_shown_whole_on_one_line() -> None:
    name = "Very long name " * 44
    payload = _sample_state_payload()
    payload["players"][1].update(username=name, tags=["napping"])

    rendered = format_table_screen(payload)

    assert f"\n  - {name.strip()} (p2): 3 card(s) [NAPPING]\n" in rendered


def test_opponent_line_past_79_columns_is_not_broken() -> None:
    name, player_id = "N" * 50, "i" * 19
    payload = _sample_state_payload()
    payload["players"][1].update(
        username=name, player_id=player_id, tags=["napping"]
    )

    rendered = format_table_screen(payload)

    assert f"\n  - {name} ({player_id}): 3 card(s) [NAPPING]\n" in rendered


def test_other_long_server_texts_are_shown_whole() -> None:
    long = "word " * 100 + "end"
    payload = _sample_state_payload()
    payload["last_action"] = {"username": "Bob", "summary": long}
    payload["public_state"] = {"fields": [_field("note", "Note", long)]}
    payload["you"]["available_actions"] = [_simple("play", long)]
    payload["pending_choice"] = {
        "player_id": "p1",
        "prompt": long,
        "options": [{"value": "v", "label": long}],
    }

    lines = format_table_screen(payload).split("\n")

    for expected in (
        f"Last Action: Bob {long}",
        f"Note: {long}",
        long,
        f"  1. {long}",
        f"  play - {long}",
    ):
        assert expected in lines
    notice = format_game_over_notice({"winner_username": long, "reason": long})
    assert f"Result: Winner is {long}." in notice.split("\n")
    assert f"Reason: {long}" in notice.split("\n")


@pytest.mark.parametrize("name", ["sample", "president"])
def test_shipped_configs_render_from_the_real_state_message(name: str) -> None:
    config = GameConfig.from_dict(json.loads((_CONFIGS / f"{name}.json").read_text()))
    engine = make_engine(config)
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    payload = serialize_state_for_player(state, state.active_player_id)

    rendered = format_table_screen(payload)

    assert ">>> YOUR TURN <<<" in rendered
    first = payload["you"]["hand"][0]["display"]["short_label"]
    assert f"  1. {first}" in rendered

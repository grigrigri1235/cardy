"""Unit tests for the minimal Windows console table screen (Issue #32)."""

from __future__ import annotations

from typing import Any

from cardy.contracts.engine import EngineResult, GamePhase, PlayCardAction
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
    after_alice = engine.handle_action(PlayCardAction(player_id="p1", card_id=selected_card))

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


def test_format_card_label_rank_suit_and_fallbacks() -> None:
    assert format_card_label({"card_id": "c1", "rank": "10", "suit": "spades"}) == "10S"
    assert format_card_label({"card_id": "c2", "rank": "A", "suit": "hearts"}) == "AH"
    assert format_card_label({"card_id": "card-001"}) == "card-001"
    assert format_card_label({"card_id": "c3", "rank": "K"}) == "c3"
    assert format_card_label({"card_id": "c4", "rank": 5, "suit": "clubs"}) == "c4"


def test_format_table_screen_uses_rank_suit_labels_in_hand_and_top_card() -> None:
    payload = _sample_state_payload(hand_ids=["c1", "c2"])
    payload["you"]["hand"] = [
        {"card_id": "c1", "rank": "10", "suit": "spades"},
        {"card_id": "c2", "rank": "Q", "suit": "diamonds"},
    ]
    payload["table"]["top_card"] = {"card_id": "c9", "rank": "3", "suit": "clubs"}

    rendered = format_table_screen(payload)

    assert "  1. 10S" in rendered
    assert "  2. QD" in rendered
    assert "Top Card: 3C" in rendered
    assert resolve_card_selection("2", extract_hand_card_ids(payload)) == "c2"
    assert resolve_card_selection("c1", extract_hand_card_ids(payload)) == "c1"


def test_last_action_line_none_play_and_pass() -> None:
    payload = _sample_state_payload()
    assert "Last Action: (none)" in format_table_screen(payload)

    payload["last_action"] = None
    assert "Last Action: (none)" in format_table_screen(payload)

    payload["last_action"] = {
        "player_id": "p1",
        "username": "Alice",
        "action_type": "play",
        "cards": [{"card_id": "c1", "rank": "10", "suit": "spades"}],
    }
    assert "Last Action: Alice played 10S" in format_table_screen(payload)

    payload["last_action"]["cards"].append(
        {"card_id": "c2", "rank": "J", "suit": "hearts"}
    )
    assert "Last Action: Alice played 10S, JH" in format_table_screen(payload)

    payload["last_action"] = {
        "player_id": "p2",
        "username": "Bob",
        "action_type": "pass",
        "cards": [],
    }
    assert "Last Action: Bob passed" in format_table_screen(payload)


def test_last_action_line_sits_after_turn_line() -> None:
    payload = _sample_state_payload()
    lines = format_table_screen(payload).splitlines()
    turn_idx = lines.index(">>> YOUR TURN <<<")
    assert lines[turn_idx + 1] == "Last Action: (none)"


def test_last_action_line_falls_back_to_player_name_lookup() -> None:
    payload = _sample_state_payload()
    payload["last_action"] = {"player_id": "p2", "action_type": "pass"}
    assert "Last Action: Bob passed" in format_table_screen(payload)


def test_passed_marker_shown_only_for_opponents_who_passed() -> None:
    payload = _sample_state_payload(active_player_id="p1")
    payload["players"][1]["has_passed"] = True
    payload["players"][2]["has_passed"] = False
    payload["players"][0]["has_passed"] = True  # local player: not listed

    rendered = format_table_screen(payload)

    assert "  - Bob (p2): 3 card(s) [PASSED]" in rendered
    assert "  - Carol (p3): 1 card(s)" in rendered
    assert "Carol (p3): 1 card(s) [PASSED]" not in rendered
    assert rendered.count("[PASSED]") == 1


def test_last_action_line_joins_several_mixed_cards() -> None:
    payload = _sample_state_payload()
    payload["last_action"] = {
        "player_id": "p3",
        "username": "Carol",
        "action_type": "play",
        "cards": [
            {"card_id": "c1", "rank": "9", "suit": "hearts"},
            {"card_id": "blank-1"},
            {"card_id": "c3", "rank": "9", "suit": "spades"},
        ],
    }

    assert "Last Action: Carol played 9H, blank-1, 9S" in format_table_screen(payload)


def test_hand_and_top_card_mix_blank_and_attribute_cards() -> None:
    payload = _sample_state_payload(hand_ids=["c1", "card-002", "c3"])
    payload["you"]["hand"] = [
        {"card_id": "c1", "rank": "A", "suit": "spades"},
        {"card_id": "card-002"},
        {"card_id": "c3", "rank": "2", "suit": "clubs"},
    ]
    payload["table"]["top_card"] = {"card_id": "card-009"}

    rendered = format_table_screen(payload)

    assert "  1. AS" in rendered
    assert "  2. card-002" in rendered
    assert "  3. 2C" in rendered
    assert "Top Card: card-009" in rendered
    hand_ids = extract_hand_card_ids(payload)
    assert resolve_card_selection("2", hand_ids) == "card-002"
    assert resolve_card_selection("card-002", hand_ids) == "card-002"


def test_passed_markers_for_several_opponents_leave_local_line_unmarked() -> None:
    payload = _sample_state_payload(local_id="p3", active_player_id="p3")
    payload["players"][0]["has_passed"] = True
    payload["players"][1]["has_passed"] = True

    rendered = format_table_screen(payload)

    assert "Alice (p1): 2 card(s) [PASSED]" in rendered
    assert "Bob (p2): 3 card(s) [PASSED]" in rendered
    assert rendered.count("[PASSED]") == 2


def test_resolve_card_selection_accepts_label_case_insensitively() -> None:
    hand = [
        {"card_id": "c-1", "rank": "10", "suit": "spades"},
        {"card_id": "c-2", "rank": "K", "suit": "hearts"},
    ]
    payload = {"you": {"hand": hand}}
    ids = extract_hand_card_ids(payload)
    labels = extract_hand_labels(payload)
    assert labels == ["10S", "KH"]

    assert resolve_card_selection("10S", ids, labels) == "c-1"
    assert resolve_card_selection(" 10s ", ids, labels) == "c-1"
    assert resolve_card_selection("kh", ids, labels) == "c-2"
    assert resolve_card_selection("QH", ids, labels) is None
    # Index and card_id still work with labels supplied
    assert resolve_card_selection("2", ids, labels) == "c-2"
    assert resolve_card_selection("c-1", ids, labels) == "c-1"
    # Without labels, a label is not accepted
    assert resolve_card_selection("10S", ids) is None


def test_resolve_card_selection_rejects_ambiguous_label_but_index_works() -> None:
    ids = ["c-1", "c-2", "c-3"]
    labels = ["10S", "10S", "KH"]

    assert resolve_card_selection("10s", ids, labels) is None
    assert is_ambiguous_card_label("10s", labels) is True
    assert is_ambiguous_card_label("KH", labels) is False
    assert is_ambiguous_card_label("QH", labels) is False
    assert resolve_card_selection("2", ids, labels) == "c-2"
    assert resolve_card_selection("c-1", ids, labels) == "c-1"
    assert resolve_card_selection("kh", ids, labels) == "c-3"

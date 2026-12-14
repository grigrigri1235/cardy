"""President rules as hooks (#77, #78), driven through ``rules.handle_action``."""

from __future__ import annotations

import pytest

from cardy.contracts import GameAction
from cardy.contracts.errors import InvalidActionError, InvalidCardError, OutOfTurnError
from cardy.engine import rules
from cardy.engine.hooks import HookSet
from cardy.engine.model import Card, make_state
from cardy.games import president

HOOKS = HookSet(
    validate_action=president.validate_action,
    apply_action=president.apply_action,
    next_turn=president.next_turn,
    check_end=president.check_end,
    on_player_removed=president.on_player_removed,
)


def card(card_id: str, rank: str, suit: str = "spades") -> Card:
    return Card(card_id, {"rank": rank, "suit": suit})


def play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, "play", {"card_ids": list(card_ids)})


def act(state, action):
    return rules.handle_action(state, action, HOOKS)


def two_players(table=(), **kw):
    return make_state(
        players=[
            ("p1", "A", [card("a1", "5"), card("a2", "9"), card("a3", "K")]),
            ("p2", "B", [card("b1", "5", "hearts"), card("b2", "J"), card("b3", "3")]),
        ],
        table=table,
        **kw,
    )


# --- #77 ------------------------------------------------------------------------


def test_rank_order_is_3_to_ace() -> None:
    assert president.RANKS == ("3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
    assert president.rank_value(card("x", "10")) < president.rank_value(card("y", "J"))
    assert president.rank_value(card("x", "3")) < president.rank_value(card("y", "A"))


def test_any_card_allowed_on_empty_table() -> None:
    new = act(two_players(), play("p1", "a1"))
    assert new.table.top_card.card_id == "a1"
    assert new.active_player_id == "p2"
    assert new.turn_number == 1
    assert new.custom_state["last_play_player_id"] == "p1"


def test_higher_rank_is_allowed() -> None:
    state = act(two_players(), play("p1", "a1"))
    new = act(state, play("p2", "b2"))
    assert new.table.top_card.card_id == "b2"
    assert new.active_player_id == "p1"


def test_equal_rank_is_allowed() -> None:
    state = act(two_players(), play("p1", "a1"))
    new = act(state, play("p2", "b1"))
    assert new.table.top_card.card_id == "b1"


def test_lower_rank_is_rejected_and_state_unchanged() -> None:
    state = act(two_players(), play("p1", "a2"))
    with pytest.raises(InvalidCardError):
        act(state, play("p2", "b1"))
    assert state.active_player_id == "p2"
    assert state.turn_number == 1
    assert len(state.players[1].hand) == 3


def test_ten_beats_nine_not_string_order() -> None:
    state = make_state(
        players=[("p1", "A", [card("a1", "10")]), ("p2", "B", [card("b1", "9"), card("b2", "J")])],
        table=[card("t", "9")],
    )
    assert act(state, play("p1", "a1")).table.top_card.card_id == "a1"


@pytest.mark.parametrize("ids", [("a1", "a2"), ("a1", "a3")])
def test_more_than_one_card_is_rejected(ids) -> None:
    with pytest.raises(InvalidActionError):
        act(two_players(), play("p1", *ids))


def test_empty_card_ids_is_rejected() -> None:
    with pytest.raises(InvalidCardError):
        act(two_players(), play("p1"))


def test_card_not_in_hand_is_rejected() -> None:
    with pytest.raises(InvalidCardError):
        act(two_players(), play("p1", "b1"))


def test_unknown_rank_is_rejected() -> None:
    state = make_state(
        players=[("p1", "A", [card("a1", "Z")]), ("p2", "B", [card("b1", "5")])]
    )
    with pytest.raises(InvalidCardError):
        act(state, play("p1", "a1"))
    blank = make_state(players=[("p1", "A", ["a1"]), ("p2", "B", ["b1"])])
    with pytest.raises(InvalidCardError):
        act(blank, play("p1", "a1"))


def test_out_of_turn_is_rejected() -> None:
    with pytest.raises(OutOfTurnError):
        act(two_players(), play("p2", "b1"))


def test_last_card_wins_immediately() -> None:
    state = make_state(
        players=[("p1", "A", [card("a1", "A")]), ("p2", "B", [card("b1", "5"), card("b2", "6")])]
    )
    new = act(state, play("p1", "a1"))
    assert new.winner_id == "p1"
    assert new.end_reason == "empty_hand"
    assert new.active_player_id is None


# --- #78 ------------------------------------------------------------------------


def passing(player_id: str) -> GameAction:
    return GameAction(player_id, "pass", {})


def three_players(table=()):
    return make_state(
        players=[
            ("p1", "A", [card("a1", "5"), card("a2", "9"), card("a3", "K")]),
            ("p2", "B", [card("b1", "6"), card("b2", "J"), card("b3", "3")]),
            ("p3", "C", [card("c1", "7"), card("c2", "Q"), card("c3", "4")]),
        ],
        table=table,
    )


def four_players():
    return make_state(
        players=[(f"p{i}", f"N{i}", [card(f"h{i}a", "5"), card(f"h{i}b", "A")]) for i in range(1, 5)]
    )


def passed(state):
    return tuple(state.custom_state.get("passed_player_ids", ()))


def test_pass_on_empty_table_is_rejected() -> None:
    state = two_players()
    with pytest.raises(InvalidActionError):
        act(state, passing("p1"))
    assert state.active_player_id == "p1"


def test_no_auto_pass_player_without_legal_card_keeps_turn() -> None:
    # p2 holds only low cards, but nothing is passed for them.
    state = make_state(
        players=[("p1", "A", [card("a1", "A"), card("a2", "K")]), ("p2", "B", [card("b1", "3")])]
    )
    state = act(state, play("p1", "a1"))
    assert state.active_player_id == "p2"
    assert passed(state) == ()
    with pytest.raises(InvalidCardError):
        act(state, play("p2", "b1"))


def test_two_players_pass_resets_and_holder_leads() -> None:
    state = act(two_players(), play("p1", "a1"))
    new = act(state, passing("p2"))
    assert new.table.cards == ()
    assert passed(new) == ()
    assert new.custom_state["last_play_player_id"] is None
    assert new.active_player_id == "p1"
    assert new.turn_number == 1


def test_pass_does_not_move_cards_or_count_turn() -> None:
    state = act(two_players(), play("p1", "a1"))
    new = act(state, passing("p2"))
    assert [len(p.hand) for p in new.players] == [2, 3]
    assert new.turn_number == state.turn_number


def test_three_players_passed_player_is_skipped_until_reset() -> None:
    state = three_players()
    state = act(state, play("p1", "a1"))  # p1 holds, 5
    state = act(state, passing("p2"))
    assert passed(state) == ("p2",)
    assert state.active_player_id == "p3"
    assert state.table.top_card.card_id == "a1"
    state = act(state, play("p3", "c1"))  # p3 holds, 7
    assert state.active_player_id == "p1"  # p2 skipped
    state = act(state, play("p1", "a2"))  # p1 holds, 9
    assert state.active_player_id == "p3"  # p2 still skipped
    state = act(state, passing("p3"))
    # everyone but the holder passed: reset, holder leads
    assert state.table.cards == ()
    assert passed(state) == ()
    assert state.active_player_id == "p1"


def test_three_players_reset_when_all_others_pass() -> None:
    state = three_players()
    state = act(state, play("p1", "a1"))
    state = act(state, passing("p2"))
    state = act(state, passing("p3"))
    assert state.table.cards == ()
    assert passed(state) == ()
    assert state.custom_state["last_play_player_id"] is None
    assert state.active_player_id == "p1"
    # new sub-round: p2 may play again and any card is legal
    state = act(state, play("p1", "a3"))
    assert state.active_player_id == "p2"
    assert state.table.top_card.card_id == "a3"


def test_three_players_passed_stay_out_after_new_play() -> None:
    state = three_players()
    state = act(state, play("p1", "a1"))
    state = act(state, passing("p2"))
    state = act(state, play("p3", "c1"))
    assert passed(state) == ("p2",)
    assert state.active_player_id == "p1"


def test_four_players_sub_round_and_skip_order() -> None:
    state = four_players()
    state = act(state, play("p1", "h1a"))
    state = act(state, passing("p2"))
    state = act(state, play("p3", "h3b"))  # A
    assert state.active_player_id == "p4"
    state = act(state, passing("p4"))
    assert passed(state) == ("p2", "p4")
    assert state.active_player_id == "p1"  # p1 is the next non-passed seat
    state = act(state, passing("p1"))
    # p1 passed, p2 passed, p4 passed, holder p3 -> reset, p3 leads
    assert state.table.cards == ()
    assert passed(state) == ()
    assert state.active_player_id == "p3"


def test_four_players_pass_does_not_reset_while_another_can_still_play() -> None:
    state = four_players()
    state = act(state, play("p1", "h1a"))
    state = act(state, passing("p2"))
    state = act(state, passing("p3"))
    assert passed(state) == ("p2", "p3")
    assert state.active_player_id == "p4"
    assert state.table.top_card.card_id == "h1a"


def test_passed_player_cannot_act_out_of_turn() -> None:
    state = three_players()
    state = act(state, play("p1", "a1"))
    state = act(state, passing("p2"))
    with pytest.raises(OutOfTurnError):
        act(state, passing("p2"))


def test_reset_rule_when_holder_left_and_one_player_waits() -> None:
    state = make_state(
        players=[("p2", "B", [card("b1", "5")]), ("p3", "C", [card("c1", "5")])],
        table=[card("t", "7")],
        custom_state={"passed_player_ids": ("p2",), "last_play_player_id": None},
    )
    new = president._reset_if_needed(state, "p2")
    assert new.active_player_id == "p3"
    assert new.table.cards == ()


def test_reset_rule_everyone_passed_without_holder_uses_next_seat() -> None:
    state = make_state(
        players=[("p1", "A", [card("a", "5")]), ("p2", "B", [card("b", "5")]), ("p3", "C", [card("c", "5")])],
        table=[card("t", "7")],
        custom_state={"passed_player_ids": ("p1", "p2", "p3"), "last_play_player_id": None},
    )
    new = president._reset_if_needed(state, "p2")
    assert new.active_player_id == "p3"

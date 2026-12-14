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

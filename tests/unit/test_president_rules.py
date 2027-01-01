"""President JSON rules (#77, #78), driven through ``rules.handle_action``."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidActionError, InvalidCardError, OutOfTurnError
from cardy.engine import rules
from cardy.engine.model import Card, make_state
from cardy.interpreter.runtime import RuleInterpreter

CONFIG = GameConfig.from_json_file(
    Path(__file__).resolve().parents[2] / "configs" / "president.json"
)
INTERPRETER = RuleInterpreter(CONFIG)


def card(card_id: str, rank: str, suit: str = "spades") -> Card:
    return Card(card_id, {"rank": rank, "suit": suit})


def play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, "play", {"card_ids": list(card_ids)})


def act(state, action):
    return rules.handle_action(state, action, INTERPRETER)


def fields(state) -> dict:
    return {f["key"]: f["value"] for f in state.public_state["fields"]}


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
    assert list(CONFIG.rules["orderings"]["ranks"]) == [
        "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A",
    ]
    for low, high in (("10", "J"), ("3", "A")):
        up = make_state(
            players=[("p1", "A", [card("a", high), card("x", "5")]), ("p2", "B", [card("b", "5")])],
            table=[card("t", low)],
        )
        assert act(up, play("p1", "a")).table.top_card.card_id == "a"
        down = make_state(
            players=[("p1", "A", [card("a", low), card("x", "5")]), ("p2", "B", [card("b", "5")])],
            table=[card("t", high)],
        )
        with pytest.raises(InvalidCardError):
            act(down, play("p1", "a"))


def test_any_card_allowed_on_empty_table() -> None:
    new = act(two_players(), play("p1", "a1"))
    assert new.table.top_card.card_id == "a1"
    assert new.active_player_id == "p2"
    assert new.turn_number == 1
    assert new.vars["holder_id"] == "p1"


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
    return tuple(p.player_id for p in state.players if "passed" in p.tags)


def tagged(state, passed_ids, holder):
    """*state* with *passed_ids* tagged ``passed`` and *holder* as round holder."""
    players = tuple(
        replace(p, tags=("passed",)) if p.player_id in passed_ids else p
        for p in state.players
    )
    return replace(state, players=players, vars={"holder_id": holder})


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
    assert new.vars["holder_id"] is None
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
    assert state.vars["holder_id"] is None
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
    )
    new = act(tagged(state, (), None), passing("p2"))
    assert new.active_player_id == "p3"
    assert new.table.cards == ()


def test_reset_rule_everyone_passed_without_holder_uses_next_seat() -> None:
    state = make_state(
        players=[("p1", "A", [card("a", "5")]), ("p2", "B", [card("b", "5")]), ("p3", "C", [card("c", "5")])],
        table=[card("t", "7")],
        active_player_id="p2",
    )
    new = act(tagged(state, ("p1", "p3"), None), passing("p2"))
    assert new.active_player_id == "p3"


# --- #79 ------------------------------------------------------------------------


def remove(state, player_id):
    return rules.remove_player(state, player_id, INTERPRETER)


def sub_round(players, table, passed_ids=(), holder=None, active=None):
    state = make_state(players=players, table=table, active_player_id=active)
    return tagged(state, passed_ids, holder)


def hand3(prefix):
    return [card(f"{prefix}1", "5"), card(f"{prefix}2", "9")]


def test_disconnect_of_passed_player_drops_them_from_passed_list() -> None:
    state = sub_round(
        [("p1", "A", hand3("a")), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
        [card("t", "7")],
        passed_ids=("p2",),
        holder="p1",
        active="p3",
    )
    new = remove(state, "p2")
    assert passed(new) == ()
    assert new.active_player_id == "p3"
    assert new.table.top_card.card_id == "t"


def test_disconnect_of_active_player_skips_to_non_passed_player() -> None:
    state = sub_round(
        [
            ("p1", "A", hand3("a")),
            ("p2", "B", hand3("b")),
            ("p3", "C", hand3("c")),
            ("p4", "D", hand3("d")),
        ],
        [card("t", "7")],
        passed_ids=("p3",),
        holder="p1",
        active="p2",
    )
    new = remove(state, "p2")
    assert new.active_player_id == "p4"
    assert passed(new) == ("p3",)


def test_disconnect_of_active_player_wraps_past_passed_players() -> None:
    state = sub_round(
        [("p1", "A", hand3("a")), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
        [card("t", "7")],
        passed_ids=("p1",),
        holder="p2",
        active="p3",
    )
    new = remove(state, "p3")
    # p1 passed and p2 is the holder with no one else open: sub-round resets.
    assert new.active_player_id == "p2"
    assert new.table.cards == ()
    assert passed(new) == ()


def test_holder_disconnects_others_still_open_clears_holder_keeps_table() -> None:
    state = sub_round(
        [("p1", "A", hand3("a")), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
        [card("t", "7")],
        holder="p1",
        active="p2",
    )
    new = remove(state, "p1")
    assert new.vars["holder_id"] is None
    assert new.table.top_card.card_id == "t"
    assert new.active_player_id == "p2"
    assert new.phase is GamePhase.PLAYING


def test_holder_disconnects_one_non_passed_player_left_leads_new_sub_round() -> None:
    state = sub_round(
        [
            ("p1", "A", hand3("a")),
            ("p2", "B", hand3("b")),
            ("p3", "C", hand3("c")),
            ("p4", "D", hand3("d")),
        ],
        [card("t", "7")],
        passed_ids=("p2", "p3"),
        holder="p1",
        active="p4",
    )
    new = remove(state, "p1")
    assert new.table.cards == ()
    assert passed(new) == ()
    assert new.vars["holder_id"] is None
    assert new.active_player_id == "p4"


def test_holder_disconnects_everyone_else_passed_next_seat_leads() -> None:
    state = sub_round(
        [("p1", "A", hand3("a")), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
        [card("t", "7")],
        passed_ids=("p2", "p3"),
        holder="p1",
        active="p1",
    )
    # p1 is the holder and active but everyone else passed: only reachable if a
    # reset was missed. Removal still resolves it by the seat rule.
    new = remove(state, "p1")
    assert new.table.cards == ()
    assert new.active_player_id == "p2"
    assert passed(new) == ()


def test_non_holder_disconnect_leaves_only_holder_open_resets_to_holder() -> None:
    state = sub_round(
        [("p1", "A", hand3("a")), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
        [card("t", "7")],
        passed_ids=("p2",),
        holder="p1",
        active="p3",
    )
    new = remove(state, "p3")
    assert new.table.cards == ()
    assert passed(new) == ()
    assert new.active_player_id == "p1"
    assert new.vars["holder_id"] is None


def test_disconnect_down_to_one_player_ends_game() -> None:
    state = sub_round(
        [("p1", "A", hand3("a")), ("p2", "B", hand3("b"))],
        [card("t", "7")],
        holder="p1",
        active="p2",
    )
    new = remove(state, "p2")
    assert new.phase is GamePhase.FINISHED
    assert new.end_reason == "insufficient_players"
    assert new.winner_id == "p1"


def test_disconnect_with_empty_hand_player_left_still_detects_empty_hand_win() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a1", "5")]),
            ("p2", "B", hand3("b")),
            ("p3", "C", hand3("c")),
        ],
        active_player_id="p1",
    )
    after = remove(state, "p3")
    assert after.phase is GamePhase.PLAYING
    won = act(after, play("p1", "a1"))
    assert won.winner_id == "p1"
    assert won.end_reason == "empty_hand"
    assert won.active_player_id is None


def test_removal_in_other_phase_is_untouched() -> None:
    state = make_state(
        players=[("p1", "A", hand3("a")), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
        phase=GamePhase.LOBBY,
    )
    new = remove(state, "p2")
    assert [p.player_id for p in new.players] == ["p1", "p3"]


# --- #82 ------------------------------------------------------------------------


def two_state(top_rank=None):
    return make_state(
        players=[
            ("p1", "A", [card("a2", "2"), card("a1", "5")]),
            ("p2", "B", [card("b1", "5"), card("b2", "6")]),
        ],
        table=[card("t", top_rank)] if top_rank else (),
    )


def test_two_is_legal_on_empty_table() -> None:
    new = act(two_state(), play("p1", "a2"))
    assert [c.card_id for c in new.players[0].hand.cards] == ["a1"]


@pytest.mark.parametrize("top", ["3", "10", "A"])
def test_two_is_legal_on_any_card(top) -> None:
    new = act(two_state(top), play("p1", "a2"))
    assert [c.card_id for c in new.players[0].hand.cards] == ["a1"]


def test_two_in_a_multi_card_play_is_still_rejected() -> None:
    with pytest.raises(InvalidActionError):
        act(two_state("A"), play("p1", "a2", "a1"))


def test_card_with_no_rank_is_still_rejected_next_to_a_two() -> None:
    state = make_state(
        players=[("p1", "A", [card("a2", "2"), "blank"]), ("p2", "B", [card("b1", "5")])]
    )
    with pytest.raises(InvalidCardError):
        act(state, play("p1", "blank"))


# --- #83 ------------------------------------------------------------------------


def test_two_clears_table_and_same_player_keeps_the_turn() -> None:
    state = act(two_state("9"), play("p1", "a2"))
    assert state.table.cards == ()
    assert state.vars["holder_id"] is None
    assert fields(state)["round_holder"] is None
    assert state.active_player_id == "p1"
    assert state.turn_number == 1
    assert [c.card_id for c in state.players[0].hand.cards] == ["a1"]


def test_two_resets_passed_players() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a1", "5"), card("a2", "2"), card("a3", "4")]),
            ("p2", "B", hand3("b")),
            ("p3", "C", hand3("c")),
        ],
    )
    state = act(state, play("p1", "a1"))
    state = act(state, passing("p2"))
    assert passed(state) == ("p2",)
    state = act(state, passing("p3"))
    # everyone else passed: reset, p1 leads again; play a new card and a 2 later
    assert state.active_player_id == "p1"
    state = act(state, play("p1", "a2"))
    assert passed(state) == ()
    assert state.active_player_id == "p1"


def test_two_after_partial_passes_clears_passed_and_new_sub_round_starts() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a1", "5"), card("a2", "9"), card("a3", "4")]),
            ("p2", "B", [card("b1", "J"), card("b2", "2"), card("b3", "4")]),
            ("p3", "C", hand3("c")),
            ("p4", "D", hand3("d")),
        ],
    )
    state = act(state, play("p1", "a1"))
    state = act(state, play("p2", "b1"))
    state = act(state, passing("p3"))
    assert passed(state) == ("p3",)
    state = act(state, passing("p4"))
    state = act(state, passing("p1"))
    assert state.active_player_id == "p2"
    assert state.table.cards == ()
    # new sub-round, p2 leads with the 2 and keeps the turn
    state = act(state, play("p2", "b2"))
    assert state.active_player_id == "p2"
    assert passed(state) == ()
    assert state.table.cards == ()


def test_player_after_a_two_can_play_any_card_next_turn() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a2", "2"), card("a1", "5"), card("a3", "6")]),
            ("p2", "B", hand3("b")),
        ],
        table=[card("t", "A")],
    )
    state = act(state, play("p1", "a2"))
    state = act(state, play("p1", "a1"))
    assert state.table.top_card.card_id == "a1"
    assert state.active_player_id == "p2"


def test_pass_right_after_a_two_is_rejected_table_is_empty() -> None:
    state = act(two_state("A"), play("p1", "a2"))
    with pytest.raises(InvalidActionError):
        act(state, passing("p1"))


# --- #84 ------------------------------------------------------------------------


def test_two_as_final_card_wins_at_once_even_over_ace() -> None:
    state = make_state(
        players=[("p1", "A", [card("a2", "2")]), ("p2", "B", hand3("b"))],
        table=[card("t", "A")],
    )
    new = act(state, play("p1", "a2"))
    assert new.phase is GamePhase.FINISHED
    assert new.winner_id == "p1"
    assert new.end_reason == "empty_hand"
    assert new.active_player_id is None
    assert len(new.players[0].hand) == 0


def test_two_as_final_card_wins_when_it_clears_the_table_too() -> None:
    state = make_state(
        players=[("p1", "A", [card("a2", "2")]), ("p2", "B", hand3("b")), ("p3", "C", hand3("c"))],
    )
    new = act(tagged(state, ("p3",), None), play("p1", "a2"))
    assert new.winner_id == "p1"
    assert new.end_reason == "empty_hand"
    assert new.table.cards == ()
    assert new.turn_number == 1


# --- #135: public state -----------------------------------------------------------


def test_public_round_holder_is_the_username_until_a_reset() -> None:
    state = act(three_players(), play("p1", "a1"))
    assert fields(state)["round_holder"] == "A"
    state = act(state, passing("p2"))
    assert fields(state)["round_holder"] == "A"
    state = act(state, passing("p3"))
    assert fields(state)["round_holder"] is None


def test_public_draw_pile_count_is_none() -> None:
    state = act(two_players(), play("p1", "a1"))
    assert state.public_state["draw_pile_count"] is None


# --- #85: special card 2 scenarios -----------------------------------------------


def test_scenario_two_over_ace_then_same_player_leads_again() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a1", "A"), card("a2", "5")]),
            ("p2", "B", [card("b2", "2"), card("b1", "K"), card("b3", "3")]),
        ],
    )
    state = act(state, play("p1", "a1"))
    assert state.table.top_card.card_id == "a1"
    state = act(state, play("p2", "b2"))
    assert state.table.cards == ()
    assert state.active_player_id == "p2"
    state = act(state, play("p2", "b3"))
    assert state.table.top_card.card_id == "b3"
    assert state.active_player_id == "p1"


def test_scenario_two_over_empty_table_leaves_table_empty() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a2", "2"), card("a1", "5")]),
            ("p2", "B", hand3("b")),
        ],
    )
    new = act(state, play("p1", "a2"))
    assert new.table.cards == ()
    assert new.active_player_id == "p1"
    assert new.turn_number == 1
    assert passed(new) == ()


def test_scenario_two_after_partial_passes_forgives_the_passers() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a1", "5"), card("a2", "7")]),
            ("p2", "B", [card("b1", "9"), card("b2", "10")]),
            ("p3", "C", [card("c2", "2"), card("c1", "J"), card("c3", "4")]),
        ],
    )
    state = act(state, play("p1", "a1"))
    state = act(state, passing("p2"))
    assert passed(state) == ("p2",)
    state = act(state, play("p3", "c2"))
    assert passed(state) == ()
    assert state.table.cards == ()
    assert state.active_player_id == "p3"
    state = act(state, play("p3", "c3"))
    # p2 passed earlier but is back in, so p1 is next in seat order.
    assert state.active_player_id == "p1"
    state = act(state, passing("p1"))
    assert state.active_player_id == "p2"


def test_scenario_two_as_winning_final_card_over_a_king() -> None:
    state = make_state(
        players=[
            ("p1", "A", [card("a1", "K"), card("a2", "5")]),
            ("p2", "B", [card("b2", "2")]),
            ("p3", "C", hand3("c")),
        ],
    )
    state = act(state, play("p1", "a1"))
    state = act(state, play("p2", "b2"))
    assert state.winner_id == "p2"
    assert state.end_reason == "empty_hand"
    assert state.phase is GamePhase.FINISHED
    assert state.active_player_id is None

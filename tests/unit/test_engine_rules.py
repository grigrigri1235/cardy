"""Unit tests for the engine rules (cardy.engine.rules)."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine import rules
from cardy.engine.model import Card, Deck, GameState, Hand, Player, Table
from cardy.engine.rules import check_end, next_turn, play_card, remove_player


def _config(**overrides: Any) -> GameConfig:
    values: dict[str, Any] = {
        "deck_size": 12,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 4,
    }
    values.update(overrides)
    return GameConfig(**values)


def _player(player_id: str, *card_ids: str, username: str | None = None) -> Player:
    return Player(
        player_id=player_id,
        username=username or player_id.title(),
        hand=Hand(tuple(Card(cid) for cid in card_ids)),
    )


def _playing_state(
    players: tuple[Player, ...],
    *,
    active_player_id: str | None = None,
    table_cards: tuple[str, ...] = (),
    deck_cards: tuple[str, ...] = ("deck-1", "deck-2"),
    turn_number: int = 0,
    config: GameConfig | None = None,
) -> GameState:
    resolved_active = (
        active_player_id
        if active_player_id is not None
        else (players[0].player_id if players else None)
    )
    return GameState(
        config=config or _config(),
        phase=GamePhase.PLAYING,
        players=players,
        deck=Deck(tuple(Card(cid) for cid in deck_cards)),
        table=Table(tuple(Card(cid) for cid in table_cards)),
        active_player_id=resolved_active,
        turn_number=turn_number,
    )


# --- play_card: normal flow & immutability ------------------------------------


def test_play_card_normal_flow_updates_hand_table_turn_and_advances_player() -> None:
    p1 = _player("p1", "c1", "c2", "c3", username="Alice")
    p2 = _player("p2", "c4", "c5", username="Bob")
    p3 = _player("p3", "c6", "c7", username="Cara")
    state = _playing_state(
        (p1, p2, p3),
        active_player_id="p1",
        table_cards=("c0",),
        deck_cards=("d1", "d2"),
        turn_number=2,
    )

    updated = play_card(state, "p1", "c2")

    assert updated.phase is GamePhase.PLAYING
    assert updated.winner_id is None
    assert updated.end_reason is None
    assert updated.turn_number == 3
    assert updated.active_player_id == "p2"
    assert updated.deck == state.deck
    assert updated.table.cards == (Card("c0"), Card("c2"))
    assert updated.table.top_card == Card("c2")
    assert [p.player_id for p in updated.players] == ["p1", "p2", "p3"]
    assert updated.players[0].hand.cards == (Card("c1"), Card("c3"))
    assert updated.players[1] == p2
    assert updated.players[2] == p3


def test_play_card_wraps_turn_from_last_player_to_first() -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    p3 = _player("p3", "c5", "c6")
    state = _playing_state((p1, p2, p3), active_player_id="p3", turn_number=4)

    updated = play_card(state, "p3", "c5")

    assert updated.phase is GamePhase.PLAYING
    assert updated.active_player_id == "p1"
    assert updated.turn_number == 5
    assert updated.players[2].hand.cards == (Card("c6"),)


def test_play_card_is_pure_and_preserves_tuple_types() -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    state = _playing_state((p1, p2), active_player_id="p1", table_cards=("c0",))

    updated = play_card(state, "p1", "c1")

    # Original state must be completely untouched.
    assert state.turn_number == 0
    assert state.active_player_id == "p1"
    assert state.players[0].hand.cards == (Card("c1"), Card("c2"))
    assert state.table.cards == (Card("c0"),)

    # New state collections must be tuples.
    assert isinstance(updated.players, tuple)
    assert all(isinstance(p.hand.cards, tuple) for p in updated.players)
    assert isinstance(updated.table.cards, tuple)
    assert isinstance(updated.deck.cards, tuple)


def test_play_card_removes_only_first_matching_card_when_duplicates_exist() -> None:
    p1 = _player("p1", "c1", "c2", "c1")
    p2 = _player("p2", "c3", "c4")
    state = _playing_state((p1, p2), active_player_id="p1")

    updated = play_card(state, "p1", "c1")

    assert updated.players[0].hand.cards == (Card("c2"), Card("c1"))


# --- play_card: validation error ordering -------------------------------------


@pytest.mark.parametrize("phase", [GamePhase.LOBBY, GamePhase.FINISHED])
def test_play_card_non_playing_phase_raises_invalid_action_first(
    phase: GamePhase,
) -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    state = GameState(
        config=_config(),
        phase=phase,
        players=(p1, p2),
        active_player_id="p1" if phase is GamePhase.PLAYING else None,
        winner_id="p1" if phase is GamePhase.FINISHED else None,
        end_reason="empty_hand" if phase is GamePhase.FINISHED else None,
    )

    # Even with unknown player, wrong turn, and missing card -> InvalidActionError wins.
    with pytest.raises(InvalidActionError):
        play_card(state, "unknown-player", "no-such-card")

    # Even with a valid player and card -> InvalidActionError.
    with pytest.raises(InvalidActionError):
        play_card(state, "p1", "c1")


def test_play_card_unknown_player_raises_player_not_found_before_turn_and_card() -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    state = _playing_state((p1, p2), active_player_id="p1")

    with pytest.raises(PlayerNotFoundError):
        play_card(state, "unknown", "missing-card")


def test_play_card_non_active_player_raises_out_of_turn_before_invalid_card() -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    state = _playing_state((p1, p2), active_player_id="p1")

    # Card not owned by p2 must still raise OutOfTurnError rather than InvalidCardError.
    with pytest.raises(OutOfTurnError):
        play_card(state, "p2", "missing-card")

    with pytest.raises(OutOfTurnError):
        play_card(state, "p2", "c3")


def test_play_card_active_player_missing_card_raises_invalid_card() -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    state = _playing_state((p1, p2), active_player_id="p1")

    with pytest.raises(InvalidCardError):
        play_card(state, "p1", "c3")

    with pytest.raises(InvalidCardError):
        play_card(state, "p1", "nonexistent")


# --- play_card: game-ending transitions ---------------------------------------


def test_play_card_winning_play_sets_empty_hand_and_keeps_winner_in_players() -> None:
    p1 = _player("p1", "c1")
    p2 = _player("p2", "c2", "c3")
    state = _playing_state((p1, p2), active_player_id="p1", table_cards=("c0",), turn_number=3)

    finished = play_card(state, "p1", "c1")

    assert finished.phase is GamePhase.FINISHED
    assert finished.winner_id == "p1"
    assert finished.end_reason == "empty_hand"
    assert finished.active_player_id is None
    assert finished.turn_number == 4
    assert finished.table.top_card == Card("c1")
    assert [p.player_id for p in finished.players] == ["p1", "p2"]
    assert len(finished.players[0].hand) == 0


def test_play_card_max_turns_reached_picks_unique_fewest_cards_winner() -> None:
    p1 = _player("p1", "c1", "c2", "c3")
    p2 = _player("p2", "c4")
    p3 = _player("p3", "c5", "c6", "c7")
    state = _playing_state(
        (p1, p2, p3),
        active_player_id="p1",
        turn_number=2,
        config=_config(max_turns=3),
    )

    finished = play_card(state, "p1", "c1")

    assert finished.phase is GamePhase.FINISHED
    assert finished.end_reason == "max_turns"
    assert finished.winner_id == "p2"
    assert finished.active_player_id is None
    assert finished.turn_number == 3
    assert [p.player_id for p in finished.players] == ["p1", "p2", "p3"]


def test_play_card_max_turns_reached_tie_sets_winner_none() -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3")
    state = _playing_state(
        (p1, p2),
        active_player_id="p1",
        turn_number=2,
        config=_config(max_turns=3),
    )

    finished = play_card(state, "p1", "c1")

    assert finished.phase is GamePhase.FINISHED
    assert finished.end_reason == "max_turns"
    assert finished.winner_id is None
    assert finished.active_player_id is None
    assert finished.turn_number == 3


def test_play_card_empty_hand_beats_max_turns_on_final_turn() -> None:
    p1 = _player("p1", "c1")
    p2 = _player("p2", "c2", "c3")
    state = _playing_state(
        (p1, p2),
        active_player_id="p1",
        turn_number=2,
        config=_config(max_turns=3),
    )

    finished = play_card(state, "p1", "c1")

    assert finished.phase is GamePhase.FINISHED
    assert finished.end_reason == "empty_hand"
    assert finished.winner_id == "p1"
    assert finished.active_player_id is None
    assert finished.turn_number == 3


# --- next_turn ----------------------------------------------------------------


def test_next_turn_advances_sequentially_and_wraps_around() -> None:
    players = (_player("p1", "c1"), _player("p2", "c2"), _player("p3", "c3"))
    s0 = _playing_state(players, active_player_id="p1", turn_number=7)

    s1 = next_turn(s0)
    assert s1.active_player_id == "p2"

    s2 = next_turn(s1)
    assert s2.active_player_id == "p3"

    s3 = next_turn(s2)
    assert s3.active_player_id == "p1"


def test_next_turn_single_player_wraps_to_self() -> None:
    p1 = _player("p1", "c1")
    state = _playing_state((p1,), active_player_id="p1")

    updated = next_turn(state)

    assert updated.active_player_id == "p1"


def test_next_turn_preserves_all_other_fields_and_does_not_mutate() -> None:
    players = (_player("p1", "c1"), _player("p2", "c2"))
    state = _playing_state(
        players,
        active_player_id="p1",
        table_cards=("c0",),
        deck_cards=("d1", "d2"),
        turn_number=5,
    )

    updated = next_turn(state)

    assert state.active_player_id == "p1"
    assert updated.active_player_id == "p2"
    assert updated.turn_number == state.turn_number
    assert updated.players == state.players
    assert updated.table == state.table
    assert updated.deck == state.deck
    assert updated.phase is state.phase
    assert updated.winner_id is None
    assert updated.end_reason is None
    assert updated.config is state.config


@pytest.mark.parametrize("phase", [GamePhase.LOBBY, GamePhase.FINISHED])
def test_next_turn_non_playing_phase_raises_invalid_action(phase: GamePhase) -> None:
    state = GameState(
        config=_config(),
        phase=phase,
        players=(_player("p1", "c1"), _player("p2", "c2")),
        active_player_id=None,
    )

    with pytest.raises(InvalidActionError):
        next_turn(state)


def test_next_turn_malformed_playing_states_raise_invalid_action() -> None:
    no_players = GameState(
        config=_config(),
        phase=GamePhase.PLAYING,
        players=(),
        active_player_id=None,
    )
    with pytest.raises(InvalidActionError):
        next_turn(no_players)

    none_active = GameState(
        config=_config(),
        phase=GamePhase.PLAYING,
        players=(_player("p1", "c1"), _player("p2", "c2")),
        active_player_id=None,
    )
    with pytest.raises(InvalidActionError):
        next_turn(none_active)

    missing_active = GameState(
        config=_config(),
        phase=GamePhase.PLAYING,
        players=(_player("p1", "c1"), _player("p2", "c2")),
        active_player_id="p99",
    )
    with pytest.raises(InvalidActionError):
        next_turn(missing_active)


# --- check_end ----------------------------------------------------------------


def test_check_end_returns_unchanged_for_lobby_finished_and_ongoing_playing() -> None:
    lobby = GameState(
        config=_config(max_turns=1),
        phase=GamePhase.LOBBY,
        players=(),
        turn_number=10,
    )
    assert check_end(lobby) == lobby

    finished = GameState(
        config=_config(),
        phase=GamePhase.FINISHED,
        players=(_player("p1"), _player("p2", "c2")),
        winner_id="p1",
        end_reason="empty_hand",
        active_player_id=None,
        turn_number=4,
    )
    assert check_end(finished) == finished

    ongoing = _playing_state(
        (_player("p1", "c1"), _player("p2", "c2")),
        active_player_id=None,
        turn_number=2,
        config=_config(max_turns=5),
    )
    assert check_end(ongoing) == ongoing


def test_check_end_insufficient_players_one_and_zero() -> None:
    one_left = _playing_state((_player("p1", "c1"),), active_player_id="p1", turn_number=3)
    res_one = check_end(one_left)
    assert res_one.phase is GamePhase.FINISHED
    assert res_one.end_reason == "insufficient_players"
    assert res_one.winner_id == "p1"
    assert res_one.active_player_id is None
    assert [p.player_id for p in res_one.players] == ["p1"]

    zero_left = _playing_state((), active_player_id=None, turn_number=3)
    res_zero = check_end(zero_left)
    assert res_zero.phase is GamePhase.FINISHED
    assert res_zero.end_reason == "insufficient_players"
    assert res_zero.winner_id is None
    assert res_zero.active_player_id is None
    assert res_zero.players == ()


def test_check_end_empty_hand_single_and_multiple_winners() -> None:
    single = _playing_state(
        (_player("p1", "c1"), _player("p2"), _player("p3", "c3")),
        active_player_id="p2",
    )
    res_single = check_end(single)
    assert res_single.phase is GamePhase.FINISHED
    assert res_single.end_reason == "empty_hand"
    assert res_single.winner_id == "p2"
    assert res_single.active_player_id is None
    assert [p.player_id for p in res_single.players] == ["p1", "p2", "p3"]

    multiple = _playing_state(
        (_player("p1", "c1"), _player("p2"), _player("p3")),
        active_player_id="p1",
    )
    res_multiple = check_end(multiple)
    assert res_multiple.phase is GamePhase.FINISHED
    assert res_multiple.end_reason == "empty_hand"
    assert res_multiple.winner_id == "p2"
    assert res_multiple.active_player_id is None


@pytest.mark.parametrize(
    "max_turns,turn_number,expected_finished",
    [
        (None, 50, False),
        (5, 4, False),
        (5, 5, True),
        (5, 6, True),
    ],
)
def test_check_end_max_turns_thresholds(
    max_turns: int | None, turn_number: int, expected_finished: bool
) -> None:
    state = _playing_state(
        (_player("p1", "c1", "c2"), _player("p2", "c3")),
        active_player_id="p1",
        turn_number=turn_number,
        config=_config(max_turns=max_turns),
    )

    result = check_end(state)

    if expected_finished:
        assert result.phase is GamePhase.FINISHED
        assert result.end_reason == "max_turns"
        assert result.winner_id == "p2"
        assert result.active_player_id is None
    else:
        assert result == state


def test_check_end_max_turns_unique_winner_two_way_tie_and_partial_tie() -> None:
    unique = _playing_state(
        (_player("p1", "c1", "c2"), _player("p2", "c3"), _player("p3", "c4", "c5", "c6")),
        turn_number=4,
        config=_config(max_turns=4),
    )
    res_unique = check_end(unique)
    assert res_unique.winner_id == "p2"
    assert res_unique.end_reason == "max_turns"

    two_way_tie = _playing_state(
        (_player("p1", "c1", "c2"), _player("p2", "c3", "c4")),
        turn_number=4,
        config=_config(max_turns=4),
    )
    res_two_way = check_end(two_way_tie)
    assert res_two_way.phase is GamePhase.FINISHED
    assert res_two_way.end_reason == "max_turns"
    assert res_two_way.winner_id is None
    assert res_two_way.active_player_id is None

    partial_tie = _playing_state(
        (_player("p1", "c1"), _player("p2", "c2", "c3", "c4"), _player("p3", "c5")),
        turn_number=4,
        config=_config(max_turns=4),
    )
    res_partial = check_end(partial_tie)
    assert res_partial.phase is GamePhase.FINISHED
    assert res_partial.end_reason == "max_turns"
    assert res_partial.winner_id is None
    assert res_partial.active_player_id is None


def test_check_end_condition_priority_order() -> None:
    # insufficient_players beats empty_hand and max_turns
    insufficient_beats_all = _playing_state(
        (_player("p1"),),
        active_player_id="p1",
        turn_number=5,
        config=_config(max_turns=5),
    )
    res_one = check_end(insufficient_beats_all)
    assert res_one.end_reason == "insufficient_players"
    assert res_one.winner_id == "p1"
    assert res_one.active_player_id is None

    # empty_hand beats max_turns
    empty_beats_max = _playing_state(
        (_player("p1", "c1"), _player("p2")),
        active_player_id="p1",
        turn_number=5,
        config=_config(max_turns=5),
    )
    res_two = check_end(empty_beats_max)
    assert res_two.end_reason == "empty_hand"
    assert res_two.winner_id == "p2"
    assert res_two.active_player_id is None


# --- remove_player ------------------------------------------------------------


@pytest.mark.parametrize("phase", [GamePhase.LOBBY, GamePhase.PLAYING, GamePhase.FINISHED])
def test_remove_player_unknown_player_raises_in_all_phases(phase: GamePhase) -> None:
    state = GameState(
        config=_config(),
        phase=phase,
        players=(_player("p1", "c1"), _player("p2", "c2")),
        active_player_id="p1" if phase is GamePhase.PLAYING else None,
        winner_id="p1" if phase is GamePhase.FINISHED else None,
        end_reason="empty_hand" if phase is GamePhase.FINISHED else None,
    )

    with pytest.raises(PlayerNotFoundError):
        remove_player(state, "p99")


@pytest.mark.parametrize(
    "active_id,expected_next_active,expected_remaining",
    [
        ("p1", "p2", ["p2", "p3"]),
        ("p2", "p3", ["p1", "p3"]),
        ("p3", "p1", ["p1", "p2"]),
    ],
)
def test_remove_player_active_passes_turn_and_discards_hand(
    active_id: str,
    expected_next_active: str,
    expected_remaining: list[str],
) -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    p3 = _player("p3", "c5", "c6")
    state = _playing_state(
        (p1, p2, p3),
        active_player_id=active_id,
        table_cards=("c0",),
        deck_cards=("d1", "d2"),
        turn_number=3,
    )

    updated = remove_player(state, active_id)

    assert updated.phase is GamePhase.PLAYING
    assert updated.winner_id is None
    assert updated.end_reason is None
    assert updated.active_player_id == expected_next_active
    assert [p.player_id for p in updated.players] == expected_remaining
    assert updated.turn_number == 3
    assert updated.deck == state.deck
    assert updated.table == state.table


def test_remove_player_non_active_preserves_active_and_seating_order() -> None:
    p1 = _player("p1", "c1")
    p2 = _player("p2", "c2")
    p3 = _player("p3", "c3")
    state = _playing_state(
        (p1, p2, p3),
        active_player_id="p3",
        table_cards=("c0",),
        deck_cards=("d1",),
        turn_number=4,
    )

    updated = remove_player(state, "p1")

    assert updated.phase is GamePhase.PLAYING
    assert updated.active_player_id == "p3"
    assert [p.player_id for p in updated.players] == ["p2", "p3"]
    assert updated.turn_number == 4
    assert updated.deck == state.deck
    assert updated.table == state.table


@pytest.mark.parametrize("removed_id,expected_winner", [("p1", "p2"), ("p2", "p1")])
def test_remove_player_two_to_one_ends_game_for_active_and_non_active(
    removed_id: str, expected_winner: str
) -> None:
    p1 = _player("p1", "c1", "c2")
    p2 = _player("p2", "c3", "c4")
    state = _playing_state(
        (p1, p2),
        active_player_id="p1",
        table_cards=("c0",),
        deck_cards=("d1",),
        turn_number=2,
    )

    finished = remove_player(state, removed_id)

    assert finished.phase is GamePhase.FINISHED
    assert finished.end_reason == "insufficient_players"
    assert finished.winner_id == expected_winner
    assert finished.active_player_id is None
    assert [p.player_id for p in finished.players] == [expected_winner]
    assert finished.turn_number == 2
    assert finished.deck == state.deck
    assert finished.table == state.table


def test_remove_player_one_to_zero_ends_game_with_no_winner() -> None:
    state = _playing_state((_player("p1", "c1"),), active_player_id="p1", turn_number=1)

    finished = remove_player(state, "p1")

    assert finished.phase is GamePhase.FINISHED
    assert finished.end_reason == "insufficient_players"
    assert finished.winner_id is None
    assert finished.active_player_id is None
    assert finished.players == ()


def test_remove_player_in_lobby_only_removes_player() -> None:
    p1 = _player("p1")
    p2 = _player("p2")
    state = GameState(
        config=_config(),
        phase=GamePhase.LOBBY,
        players=(p1, p2),
        deck=Deck((Card("d1"), Card("d2"))),
        table=Table(()),
        active_player_id=None,
        turn_number=0,
    )

    updated = remove_player(state, "p1")

    assert updated.phase is GamePhase.LOBBY
    assert updated.players == (p2,)
    assert updated.active_player_id is None
    assert updated.winner_id is None
    assert updated.end_reason is None
    assert updated.turn_number == 0
    assert updated.deck == state.deck
    assert updated.table == state.table


def test_remove_player_in_finished_keeps_winner_reason_and_phase() -> None:
    p1 = _player("p1")
    p2 = _player("p2", "c2")
    p3 = _player("p3", "c3")
    state = GameState(
        config=_config(),
        phase=GamePhase.FINISHED,
        players=(p1, p2, p3),
        deck=Deck((Card("d1"),)),
        table=Table((Card("c1"),)),
        active_player_id=None,
        winner_id="p1",
        end_reason="empty_hand",
        turn_number=5,
    )

    after_non_winner = remove_player(state, "p2")
    assert after_non_winner.phase is GamePhase.FINISHED
    assert after_non_winner.winner_id == "p1"
    assert after_non_winner.end_reason == "empty_hand"
    assert after_non_winner.active_player_id is None
    assert after_non_winner.turn_number == 5
    assert after_non_winner.deck == state.deck
    assert after_non_winner.table == state.table
    assert [p.player_id for p in after_non_winner.players] == ["p1", "p3"]

    # Even removing the winner in FINISHED does not raise or alter winner/end_reason.
    after_winner = remove_player(after_non_winner, "p1")
    assert after_winner.phase is GamePhase.FINISHED
    assert after_winner.winner_id == "p1"
    assert after_winner.end_reason == "empty_hand"
    assert after_winner.active_player_id is None
    assert [p.player_id for p in after_winner.players] == ["p3"]


def test_remove_player_is_pure_and_returns_tuple_players() -> None:
    p1 = _player("p1", "c1")
    p2 = _player("p2", "c2")
    p3 = _player("p3", "c3")
    state = _playing_state((p1, p2, p3), active_player_id="p1")

    updated = remove_player(state, "p2")

    assert [p.player_id for p in state.players] == ["p1", "p2", "p3"]
    assert isinstance(updated.players, tuple)


# --- No NotImplementedError guard ---------------------------------------------


def test_rules_module_has_no_not_implemented_error() -> None:
    assert "NotImplementedError" not in inspect.getsource(rules)

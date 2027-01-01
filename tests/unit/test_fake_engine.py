"""Unit tests verifying FakeGameEngine and engine boundary protocols."""

from __future__ import annotations

import pytest

from cardy.contracts.engine import (
    AvailableAction,
    CardProtocol,
    GameEngineProtocol,
    ACTION_PASS,
    ACTION_PLAY,
    CUSTOM_STATE_PASSED_PLAYERS,
    GameAction,
    GamePhase,
    GameStateProtocol,
    HandProtocol,
    PlayCardAction,
    PlayerProtocol,
    TableProtocol,
)
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from tests.doubles.fake_engine import FakeGameEngine


def test_fake_engine_satisfies_protocols() -> None:
    engine = FakeGameEngine(hands={"p1": ["c1", "c2"], "p2": ["c3", "c4"]})
    assert isinstance(engine, GameEngineProtocol)
    assert engine.get_state().phase is GamePhase.LOBBY

    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    assert isinstance(state, GameStateProtocol)
    assert state.phase is GamePhase.PLAYING
    assert state.active_player_id == "p1"
    assert isinstance(state.table, TableProtocol)
    assert state.table.top_card is None
    assert len(state.players) == 2
    for player in state.players:
        assert isinstance(player, PlayerProtocol)
        assert isinstance(player.hand, HandProtocol)
        assert len(player.hand) == 2
        for card in player.hand.cards:
            assert isinstance(card, CardProtocol)


def test_fake_engine_turn_validation_and_card_in_hand_and_win() -> None:
    engine = FakeGameEngine(hands={"p1": ["c1"], "p2": ["c2", "c3"]})
    engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    with pytest.raises(OutOfTurnError):
        engine.handle_action(PlayCardAction(player_id="p2", card_id="c2"))

    with pytest.raises(InvalidCardError):
        engine.handle_action(PlayCardAction(player_id="p1", card_id="nonexistent"))

    result = engine.handle_action(PlayCardAction(player_id="p1", card_id="c1"))
    assert result.game_over is True
    assert result.winner_id == "p1"
    assert result.state.phase is GamePhase.FINISHED
    assert result.state.winner_id == "p1"
    assert result.state.active_player_id is None
    assert result.state.table.top_card is not None
    assert result.state.table.top_card.card_id == "c1"

    with pytest.raises(InvalidActionError):
        engine.handle_action(PlayCardAction(player_id="p2", card_id="c2"))


def test_fake_engine_remove_player_mid_game_and_forfeit_win() -> None:
    engine = FakeGameEngine(hands={"p1": ["c1", "c2"], "p2": ["c3", "c4"], "p3": ["c5", "c6"]})
    engine.start_game([("p1", "Alice"), ("p2", "Bob"), ("p3", "Cara")])

    # Remove active player p1 -> turn rotates to p2, game continues
    res1 = engine.remove_player("p1")
    assert res1.game_over is False
    assert res1.state.phase is GamePhase.PLAYING
    assert res1.state.active_player_id == "p2"
    assert [p.player_id for p in res1.state.players] == ["p2", "p3"]

    # Remove p2 -> <2 players remain -> FINISHED with p3 as winner
    res2 = engine.remove_player("p2")
    assert res2.game_over is True
    assert res2.winner_id == "p3"
    assert res2.state.phase is GamePhase.FINISHED
    assert res2.state.active_player_id is None

    with pytest.raises(PlayerNotFoundError):
        engine.remove_player("unknown")


def _play(player_id: str, *card_ids: str) -> GameAction:
    return GameAction(player_id, ACTION_PLAY, {"card_ids": list(card_ids)})


def _pass(player_id: str) -> GameAction:
    return GameAction(player_id, ACTION_PASS, {})


def _three_player_engine() -> FakeGameEngine:
    engine = FakeGameEngine(
        hands={"p1": ["a1", "a2", "a3"], "p2": ["b1", "b2"], "p3": ["c1", "c2"]},
        card_attributes={"a1": {"rank": "3", "suit": "H"}},
    )
    engine.start_game([("p1", "Alice"), ("p2", "Bob"), ("p3", "Cara")])
    return engine


def test_action_play_plays_all_cards_in_order_and_sets_last_action() -> None:
    engine = _three_player_engine()
    result = engine.handle_action(_play("p1", "a2", "a1"))

    assert [c.card_id for c in result.state.table.cards] == ["a2", "a1"]
    assert result.state.active_player_id == "p2"
    last = result.state.last_action
    assert last is not None
    assert (last.player_id, last.username, last.action_type) == ("p1", "Alice", "play")
    assert [c.card_id for c in last.cards] == ["a2", "a1"]
    assert last.cards[1].to_dict() == {"card_id": "a1", "rank": "3", "suit": "H"}
    assert result.state.custom_state[CUSTOM_STATE_PASSED_PLAYERS] == ()


def test_action_play_with_unowned_card_changes_nothing() -> None:
    engine = _three_player_engine()
    with pytest.raises(InvalidCardError):
        engine.handle_action(_play("p1", "a1", "nope"))
    state = engine.get_state()
    assert len(state.players[0].hand) == 3
    assert state.table.top_card is None


def test_action_validation_errors() -> None:
    engine = _three_player_engine()
    with pytest.raises(OutOfTurnError):
        engine.handle_action(_play("p2", "b1"))
    with pytest.raises(PlayerNotFoundError):
        engine.handle_action(_pass("ghost"))
    with pytest.raises(InvalidActionError):
        engine.handle_action(GameAction("p1", "shrug", {}))
    with pytest.raises(InvalidActionError):
        engine.handle_action(_play("p1"))


def test_pass_on_empty_table_is_invalid() -> None:
    engine = _three_player_engine()
    with pytest.raises(InvalidActionError):
        engine.handle_action(_pass("p1"))


def test_pass_skips_passed_players_and_resets_sub_round() -> None:
    engine = _three_player_engine()
    engine.handle_action(_play("p1", "a1"))

    res = engine.handle_action(_pass("p2"))
    assert res.state.active_player_id == "p3"
    assert res.state.custom_state[CUSTOM_STATE_PASSED_PLAYERS] == ("p2",)
    assert res.state.last_action is not None
    assert res.state.last_action.action_type == "pass"
    assert res.state.last_action.cards == ()

    engine.handle_action(_play("p3", "c1"))
    # p2 is skipped, so the turn returns to p1.
    assert engine.get_state().active_player_id == "p1"

    engine.handle_action(_pass("p1"))
    # Every other active player has passed: table clears, p3 leads again.
    state = engine.get_state()
    assert state.table.top_card is None
    assert state.active_player_id == "p3"
    assert state.custom_state[CUSTOM_STATE_PASSED_PLAYERS] == ()
    assert state.last_action is not None
    assert state.last_action.action_type == "pass"


def test_action_play_winning_last_cards_finishes_game() -> None:
    engine = _three_player_engine()
    engine.handle_action(_play("p1", "a1"))
    result = engine.handle_action(_play("p2", "b1", "b2"))
    assert result.game_over is True
    assert result.winner_id == "p2"
    assert result.state.active_player_id is None


def test_old_play_card_action_still_sets_last_action() -> None:
    engine = _three_player_engine()
    result = engine.handle_action(PlayCardAction(player_id="p1", card_id="a1"))
    assert result.state.last_action is not None
    assert [c.card_id for c in result.state.last_action.cards] == ["a1"]


def test_fake_engine_publishes_actions_for_the_active_player() -> None:
    engine = FakeGameEngine(hands={"p1": ["c1", "c2"], "p2": ["c3"]})
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    assert state.available_actions == (
        AvailableAction("play", "Play", ("c1", "c2"), 1, 2),
        AvailableAction("pass", "Pass"),
    )
    finished = engine.handle_action(_play("p1", "c1", "c2")).state
    assert finished.available_actions == ()


def test_fake_engine_passes_card_display_to_its_states() -> None:
    display = {"label_template": "{a}"}
    engine = FakeGameEngine(card_display=display)
    assert engine.start_game([("p1", "A"), ("p2", "B")]).card_display == display

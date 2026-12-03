"""Unit tests verifying FakeGameEngine and engine boundary protocols."""

from __future__ import annotations

import pytest

from cardy.contracts.engine import (
    CardProtocol,
    GameEngineProtocol,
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

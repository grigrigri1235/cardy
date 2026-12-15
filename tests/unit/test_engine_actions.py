"""Generic actions through the real engine: routing, last_action, custom_state (#66, #68, #69)."""

from __future__ import annotations

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidActionError, OutOfTurnError
from cardy.engine.adapter import make_engine

PLAYERS = [("p1", "Ann"), ("p2", "Ben"), ("p3", "Cy")]


def _engine():
    engine = make_engine(
        GameConfig(deck_size=12, initial_hand_size=3, min_players=2, max_players=4, shuffle_seed=1)
    )
    engine.start_game(PLAYERS)
    return engine


def _hand(engine, player_id):
    player = next(p for p in engine.get_state().players if p.player_id == player_id)
    return [c.card_id for c in player.hand.cards]


def test_one_card_game_action_plays_like_play_card_action() -> None:
    engine = _engine()
    card = _hand(engine, "p1")[0]
    result = engine.handle_action(GameAction("p1", "play", {"card_ids": [card]}))
    assert result.state.table.top_card.card_id == card
    assert result.state.active_player_id == "p2"
    assert result.state.turn_number == 1


@pytest.mark.parametrize("kind", ["pass", "two_cards", "unknown"])
def test_real_engine_with_default_hooks_rejects_other_actions(kind: str) -> None:
    engine = _engine()
    before = engine.get_state()
    held = _hand(engine, "p1")
    action = {
        "pass": GameAction("p1", "pass", {}),
        "two_cards": GameAction("p1", "play", {"card_ids": held[:2]}),
        "unknown": GameAction("p1", "shuffle", {}),
    }[kind]
    with pytest.raises(InvalidActionError):
        engine.handle_action(action)
    assert engine.get_state() is before


def test_pass_out_of_turn_is_out_of_turn() -> None:
    engine = _engine()
    with pytest.raises(OutOfTurnError):
        engine.handle_action(GameAction("p2", "pass", {}))


def test_before_start_any_action_is_invalid() -> None:
    engine = make_engine(GameConfig(deck_size=12, initial_hand_size=3, min_players=2, max_players=4))
    with pytest.raises(InvalidActionError):
        engine.handle_action(GameAction("p1", "pass", {}))
    assert engine.get_state().phase is GamePhase.LOBBY

"""Unit tests for the engine data model (cardy.engine.model)."""

from __future__ import annotations

import dataclasses
import json

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    CardProtocol,
    GamePhase,
    GameStateProtocol,
    HandProtocol,
    PlayerProtocol,
    TableProtocol,
)
from cardy.engine.model import Card, Deck, GameState, Hand, Player, Table
from cardy.networking.serializer import serialize_state_for_player


def _playing_state(sample_config: GameConfig) -> GameState:
    return GameState(
        config=sample_config,
        phase=GamePhase.PLAYING,
        players=(
            Player("player-4", "Alice", Hand((Card("card-001"), Card("card-002")))),
            Player("player-7", "Bob", Hand((Card("card-003"),))),
        ),
        deck=Deck((Card("card-005"), Card("card-006"))),
        table=Table((Card("card-004"),)),
        active_player_id="player-4",
        turn_number=1,
    )


def test_literal_state_satisfies_boundary_protocols(sample_config: GameConfig) -> None:
    state = _playing_state(sample_config)
    assert isinstance(state, GameStateProtocol)
    assert isinstance(state.table, TableProtocol)
    for player in state.players:
        assert isinstance(player, PlayerProtocol)
        assert isinstance(player.hand, HandProtocol)
        for card in player.hand.cards:
            assert isinstance(card, CardProtocol)
    for card in state.table.cards:
        assert isinstance(card, CardProtocol)


def test_state_reuses_contract_game_phase(sample_config: GameConfig) -> None:
    state = GameState(config=sample_config, phase=GamePhase.LOBBY)
    assert state.phase is GamePhase.LOBBY


def test_state_defaults_describe_an_empty_game(sample_config: GameConfig) -> None:
    state = GameState(config=sample_config, phase=GamePhase.LOBBY)
    assert state.config is sample_config
    assert state.players == ()
    assert state.deck == Deck(())
    assert state.table == Table(())
    assert state.active_player_id is None
    assert state.winner_id is None
    assert state.turn_number == 0
    assert state.end_reason is None


def test_hand_len_counts_cards() -> None:
    assert len(Hand()) == 0
    assert len(Hand((Card("card-001"), Card("card-002")))) == 2


def test_deck_len_counts_cards() -> None:
    assert len(Deck()) == 0
    assert len(Deck((Card("card-001"),))) == 1


def test_table_top_card_is_last_card_or_none() -> None:
    assert Table().top_card is None
    assert Table((Card("card-001"), Card("card-002"))).top_card == Card("card-002")


def test_card_holds_only_card_id() -> None:
    assert [f.name for f in dataclasses.fields(Card)] == ["card_id"]


@pytest.mark.parametrize(
    "instance,field_name",
    [
        (Card("card-001"), "card_id"),
        (Hand(), "cards"),
        (Player("player-1", "Alice", Hand()), "hand"),
        (Table(), "cards"),
        (Deck(), "cards"),
    ],
)
def test_model_objects_are_frozen(instance: object, field_name: str) -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(instance, field_name, None)


def test_game_state_is_frozen_and_updated_with_replace(sample_config: GameConfig) -> None:
    state = _playing_state(sample_config)
    with pytest.raises(dataclasses.FrozenInstanceError):
        state.phase = GamePhase.FINISHED  # type: ignore[misc]

    finished = dataclasses.replace(
        state, phase=GamePhase.FINISHED, winner_id="player-7", end_reason="empty_hand"
    )
    assert finished.phase is GamePhase.FINISHED
    assert finished.end_reason == "empty_hand"
    assert state.phase is GamePhase.PLAYING
    assert state.winner_id is None


def test_equal_literals_are_equal_and_hashable(sample_config: GameConfig) -> None:
    assert _playing_state(sample_config) == _playing_state(sample_config)
    assert hash(_playing_state(sample_config)) == hash(_playing_state(sample_config))


def test_serializer_reads_model_state_and_never_leaks_deck_or_seed() -> None:
    config = GameConfig(
        deck_size=52, initial_hand_size=5, min_players=2, max_players=4, shuffle_seed=987654321
    )
    state = _playing_state(config)
    payload = serialize_state_for_player(state, "player-7")

    assert payload["phase"] == "PLAYING"
    assert payload["you"]["hand"] == [{"card_id": "card-003"}]
    assert payload["players"] == [
        {"player_id": "player-4", "username": "Alice", "card_count": 2, "is_active": True},
        {"player_id": "player-7", "username": "Bob", "card_count": 1, "is_active": False},
    ]
    assert payload["table"] == {
        "cards": [{"card_id": "card-004"}],
        "top_card": {"card_id": "card-004"},
        "count": 1,
    }

    encoded = json.dumps(payload)
    for hidden in ("card-001", "card-002", "card-005", "card-006", "987654321", "deck"):
        assert hidden not in encoded

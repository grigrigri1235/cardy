"""Core unit tests for cardy.engine.setup (owner: Udi, issue #6)."""

from __future__ import annotations

import random

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import InvalidActionError
from cardy.engine.adapter import make_engine
from cardy.engine.model import Table, make_state
from cardy.engine.setup import create_game, start_game


def _cfg(**overrides: object) -> GameConfig:
    base: dict[str, object] = {
        "deck_size": 12,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 4,
    }
    base.update(overrides)
    return GameConfig(**base)  # type: ignore[arg-type]


def test_create_game_returns_unshuffled_lobby_state(sample_config: GameConfig) -> None:
    state = create_game(sample_config)
    assert state.config is sample_config
    assert state.phase is GamePhase.LOBBY
    assert state.players == ()
    assert state.table == Table(())
    assert state.active_player_id is None
    assert state.winner_id is None
    assert state.turn_number == 0
    assert state.end_reason is None
    assert len(state.deck) == 52
    assert [c.card_id for c in state.deck.cards[:3]] == ["card-001", "card-002", "card-003"]
    assert state.deck.cards[-1].card_id == "card-052"
    assert len({c.card_id for c in state.deck.cards}) == 52
    assert all(not c.card_id.isdigit() for c in state.deck.cards)


def test_create_game_continues_past_999_cards() -> None:
    state = create_game(_cfg(deck_size=1001, initial_hand_size=1))
    assert state.deck.cards[998].card_id == "card-999"
    assert state.deck.cards[999].card_id == "card-1000"
    assert state.deck.cards[1000].card_id == "card-1001"


def test_start_game_seats_players_deals_and_preserves_arbitrary_ids() -> None:
    cfg = _cfg(deck_size=10, initial_hand_size=2)
    lobby = create_game(cfg)
    players = [("player-4", "Hana"), ("player-9", "Omar"), ("player-12", "Lior")]
    playing = start_game(lobby, players, random.Random(42))

    assert playing.phase is GamePhase.PLAYING
    assert [(p.player_id, p.username) for p in playing.players] == players
    assert playing.active_player_id == "player-4"
    assert playing.table == Table(())
    assert playing.winner_id is None
    assert playing.turn_number == 0
    assert playing.end_reason is None
    assert all(len(p.hand) == 2 for p in playing.players)
    assert len(playing.deck) == 4
    dealt_and_left = [c for p in playing.players for c in p.hand.cards] + list(playing.deck.cards)
    assert set(dealt_and_left) == set(lobby.deck.cards)
    assert len(dealt_and_left) == 10


def test_start_game_determinism_and_rng_isolation() -> None:
    cfg = _cfg(shuffle_seed=999)
    lobby = create_game(cfg)
    players = [("player-1", "A"), ("player-2", "B")]
    s1 = start_game(lobby, players, random.Random(7))
    s2 = start_game(lobby, players, random.Random(7))
    s3 = start_game(lobby, players, random.Random(8))
    assert s1 == s2
    assert s1.players != s3.players
    assert start_game(lobby, players, None).phase is GamePhase.PLAYING


def test_start_game_does_not_mutate_input_state() -> None:
    lobby = create_game(_cfg())
    before_deck = lobby.deck.cards
    _ = start_game(lobby, [("player-1", "A"), ("player-2", "B")], random.Random(1))
    assert lobby.phase is GamePhase.LOBBY
    assert lobby.players == ()
    assert lobby.deck.cards == before_deck


@pytest.mark.parametrize("bad_phase", [GamePhase.PLAYING, GamePhase.FINISHED])
def test_start_game_rejects_non_lobby_phase(bad_phase: GamePhase) -> None:
    state = make_state(phase=bad_phase)
    with pytest.raises(InvalidActionError):
        start_game(state, [("player-1", "A"), ("player-2", "B")], random.Random(1))


@pytest.mark.parametrize(
    "bad_players",
    [
        [("player-1", "Solo")],
        [("p1", "A"), ("p2", "B"), ("p3", "C"), ("p4", "D"), ("p5", "E")],
        [("player-1", "Alice"), ("player-1", "Bob")],
    ],
)
def test_start_game_rejects_invalid_player_lists(bad_players: list[tuple[str, str]]) -> None:
    lobby = create_game(_cfg(min_players=2, max_players=4))
    with pytest.raises(InvalidActionError):
        start_game(lobby, bad_players, random.Random(1))


def test_engine_adapter_starts_game_with_real_setup() -> None:
    engine = make_engine(_cfg(shuffle_seed=42))
    state = engine.start_game([("player-3", "Dana"), ("player-4", "Eli")])
    assert state.phase is GamePhase.PLAYING
    assert state.active_player_id == "player-3"
    assert len(state.players[0].hand) == 2
    assert len(state.deck) == 8

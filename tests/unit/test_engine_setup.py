"""Core unit tests for cardy.engine.setup (owner: Udi, issue #6)."""

from __future__ import annotations

import json
import random

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import InvalidActionError
from cardy.engine.adapter import make_engine
from cardy.engine.model import Card, Deck, Table, make_state
from cardy.engine.setup import create_game, start_game
from cardy.networking.serializer import serialize_state_for_player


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


def test_start_game_deals_exact_contiguous_shuffled_slices() -> None:
    cfg = _cfg(deck_size=12, initial_hand_size=3)
    lobby = create_game(cfg)
    players = [("player-10", "Alice"), ("player-20", "Bob"), ("player-30", "Cara")]

    expected_cards = list(lobby.deck.cards)
    random.Random(12345).shuffle(expected_cards)

    playing = start_game(lobby, players, random.Random(12345))
    assert playing.players[0].hand.cards == tuple(expected_cards[0:3])
    assert playing.players[1].hand.cards == tuple(expected_cards[3:6])
    assert playing.players[2].hand.cards == tuple(expected_cards[6:9])
    assert playing.deck.cards == tuple(expected_cards[9:])


def test_start_game_fails_fast_without_advancing_rng() -> None:
    lobby = create_game(_cfg(deck_size=12, initial_hand_size=2, min_players=2, max_players=3))
    short_deck_lobby = make_state(
        config=_cfg(deck_size=12, initial_hand_size=2, min_players=2, max_players=3),
        phase=GamePhase.LOBBY,
        deck=[Card("card-001"), Card("card-002"), Card("card-003")],
    )
    valid_players = [("player-1", "A"), ("player-2", "B")]

    error_cases = [
        (make_state(phase=GamePhase.PLAYING), valid_players),
        (make_state(phase=GamePhase.FINISHED), valid_players),
        (lobby, []),
        (lobby, [("player-1", "Solo")]),
        (lobby, [("p1", "A"), ("p2", "B"), ("p3", "C"), ("p4", "D")]),
        (lobby, [("player-1", "Alice"), ("player-1", "Bob")]),
        (short_deck_lobby, valid_players),
    ]
    for bad_state, bad_players in error_cases:
        rng = random.Random(99)
        before = rng.getstate()
        with pytest.raises(InvalidActionError):
            start_game(bad_state, bad_players, rng)
        assert rng.getstate() == before


def test_engine_adapter_multi_round_seeded_deal_and_serializer_safety() -> None:
    cfg = _cfg(deck_size=10, initial_hand_size=2, shuffle_seed=2024)
    engine = make_engine(cfg)

    round_one = engine.start_game([("player-1", "Hana"), ("player-2", "Omar")])
    round_two = engine.start_game([("player-3", "Dana"), ("player-4", "Eli")])

    assert round_one.players[0].hand == round_two.players[0].hand
    assert round_one.players[1].hand == round_two.players[1].hand
    assert round_two.active_player_id == "player-3"

    payload = serialize_state_for_player(round_two, "player-3")
    encoded = json.dumps(payload)
    assert payload["phase"] == "PLAYING"
    assert len(payload["you"]["hand"]) == 2
    assert "2024" not in encoded
    assert "deck" not in encoded
    for hidden_card in round_two.deck.cards + round_two.players[1].hand.cards:
        assert hidden_card.card_id not in encoded


def test_start_game_max_players_exact_deck_exhaustion_tuple_and_unseeded_variance(
    sample_config: GameConfig,
) -> None:
    cfg = _cfg(deck_size=8, initial_hand_size=2, min_players=2, max_players=4)
    lobby = create_game(cfg)
    tuple_players = (("p-1", "A"), ("p-2", "B"), ("p-3", "C"), ("p-4", "D"))
    playing = start_game(lobby, tuple_players, random.Random(5))
    assert len(playing.players) == 4
    assert playing.deck == Deck(())

    gen_playing = start_game(lobby, (pair for pair in tuple_players), random.Random(5))
    assert gen_playing == playing

    sample_lobby = create_game(sample_config)
    deals = {
        start_game(sample_lobby, [("p-1", "A"), ("p-2", "B")], None).players[0].hand
        for _ in range(5)
    }
    assert len(deals) > 1


def test_setup_direct_call_type_and_player_entry_validation() -> None:
    with pytest.raises(TypeError):
        create_game({"deck_size": 12})  # type: ignore[arg-type]

    lobby = create_game(_cfg())
    valid_players = [("p-1", "Alice"), ("p-2", "Bob")]

    with pytest.raises(TypeError):
        start_game(None, valid_players, random.Random(1))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        start_game(lobby, valid_players, 42)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        start_game(lobby, "ab", random.Random(1))  # type: ignore[arg-type]

    bad_phase_state = make_state(phase="LOBBY")  # type: ignore[arg-type]
    with pytest.raises(InvalidActionError):
        start_game(bad_phase_state, valid_players, random.Random(1))

    malformed_or_blank_players = [
        ["ab", "cd"],
        [("p-1", "Alice", "extra"), ("p-2", "Bob")],
        [("p-1",), ("p-2", "Bob")],
        [("", "Alice"), ("p-2", "Bob")],
        [("   ", "Alice"), ("p-2", "Bob")],
        [(None, "Alice"), ("p-2", "Bob")],
        [(123, "Alice"), ("p-2", "Bob")],
        [("p-1", ""), ("p-2", "Bob")],
        [("p-1", "   "), ("p-2", "Bob")],
    ]
    for bad_players in malformed_or_blank_players:
        with pytest.raises(InvalidActionError):
            start_game(lobby, bad_players, random.Random(1))  # type: ignore[arg-type]


def test_create_game_builds_cards_from_config_deck() -> None:
    deck = [{"rank": "3", "suit": "hearts"}, {"rank": "4", "suit": "hearts"}] * 3
    state = create_game(_cfg(deck=deck, deck_size=6, initial_hand_size=1))
    assert [c.card_id for c in state.deck.cards] == [f"card-{i:03d}" for i in range(1, 7)]
    assert [dict(c.attributes) for c in state.deck.cards] == deck


def test_start_game_deals_attribute_cards_and_keeps_them_all() -> None:
    deck = [{"rank": str(r), "suit": "hearts"} for r in range(3, 11)]
    state = create_game(_cfg(deck=deck, deck_size=8, initial_hand_size=2))
    started = start_game(state, [("p-1", "Alice"), ("p-2", "Bob")], random.Random(7))
    dealt = [c for p in started.players for c in p.hand.cards]
    assert all(c.attribute("suit") == "hearts" for c in dealt)
    everything = dealt + list(started.deck.cards)
    assert sorted(c.card_id for c in everything) == sorted(c.card_id for c in state.deck.cards)
    assert hash(started) == hash(started)


_ONE_ACTION = {"actions": {"wait": {"past_tense": "waited", "effects": []}}}


def test_start_game_sets_variables_to_their_start_values() -> None:
    rules = {"initial_vars": {"active": None, "count": 2}, **_ONE_ACTION}
    config = _cfg(rules=rules)
    state = start_game(create_game(config), [("p1", "Ann"), ("p2", "Ben")])
    assert dict(state.vars) == {"active": None, "count": 2}
    assert state.turn_direction == 1
    assert state.turn_number == 0
    assert state.pending_choice is None
    assert all(p.tags == () for p in state.players)


@pytest.mark.parametrize("overrides", [{}, {"rules": _ONE_ACTION}])
def test_start_game_without_variables_has_none(overrides: dict[str, object]) -> None:
    state = start_game(create_game(_cfg(**overrides)), [("p1", "Ann"), ("p2", "Ben")])
    assert dict(state.vars) == {}


def test_variables_never_reach_a_player_payload() -> None:
    config = _cfg(rules={"initial_vars": {"secret_var": "secret-value"}, **_ONE_ACTION})
    state = start_game(create_game(config), [("p1", "Ann"), ("p2", "Ben")])
    payload = json.dumps(serialize_state_for_player(state, "p1"))
    assert "secret_var" not in payload
    assert "secret-value" not in payload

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
from cardy.contracts.errors import PlayerNotFoundError
from cardy.engine.model import Card, Deck, GameState, Hand, Player, Table, make_state, with_hand
from cardy.networking.serializer import serialize_state_for_player
from tests.doubles.fake_engine import wire_card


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


def test_card_fields_are_id_and_attributes() -> None:
    assert [f.name for f in dataclasses.fields(Card)] == ["card_id", "attributes"]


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
    assert payload["you"]["hand"] == [wire_card("card-003")]
    assert payload["players"] == [
        {"player_id": "player-4", "username": "Alice", "card_count": 2, "is_active": True, "tags": []},
        {"player_id": "player-7", "username": "Bob", "card_count": 1, "is_active": False, "tags": []},
    ]
    assert payload["table"] == {
        "cards": [wire_card("card-004")],
        "top_card": wire_card("card-004"),
        "count": 1,
    }

    encoded = json.dumps(payload)
    for hidden in ("card-001", "card-002", "card-005", "card-006", "987654321", "deck"):
        assert hidden not in encoded


def test_list_inputs_are_coerced_to_tuples_and_hashable(sample_config: GameConfig) -> None:
    hand = Hand([Card("card-001"), Card("card-002")])  # type: ignore[arg-type]
    table = Table([Card("card-003")])  # type: ignore[arg-type]
    deck = Deck([Card("card-004")])  # type: ignore[arg-type]
    state = GameState(
        config=sample_config,
        phase=GamePhase.PLAYING,
        players=[Player("player-1", "Alice", hand)],  # type: ignore[arg-type]
        deck=deck,
        table=table,
    )
    assert isinstance(hand.cards, tuple)
    assert isinstance(table.cards, tuple)
    assert isinstance(deck.cards, tuple)
    assert isinstance(state.players, tuple)
    assert hand == Hand((Card("card-001"), Card("card-002")))
    assert isinstance(hash(state), int)
    replaced = dataclasses.replace(state, players=[Player("player-2", "Bob")])  # type: ignore[arg-type]
    assert isinstance(replaced.players, tuple)
    with pytest.raises(TypeError):
        Hand("card-001")  # type: ignore[arg-type]


def test_make_state_and_with_hand_helpers() -> None:
    state = make_state(
        players=[("player-4", "Alice", ["card-001"]), ("player-7", "Bob", [Card("card-002")])],
        deck=["card-003"],
        table=["card-004"],
    )
    assert state.phase is GamePhase.PLAYING
    assert state.active_player_id == "player-4"
    assert state.players[0].hand == Hand((Card("card-001"),))
    assert state.deck == Deck((Card("card-003"),))
    assert state.table == Table((Card("card-004"),))

    updated_player = with_hand(state.players[0], ["card-009"])
    assert updated_player.hand == Hand((Card("card-009"),))
    updated_state = with_hand(state, "player-7", ["card-010", "card-011"])
    assert updated_state.players[1].hand == Hand((Card("card-010"), Card("card-011")))
    assert state.players[1].hand == Hand((Card("card-002"),))  # original untouched
    with pytest.raises(PlayerNotFoundError):
        with_hand(state, "player-999", ["card-001"])

    lobby = make_state(phase=GamePhase.LOBBY)
    assert lobby.players == ()
    assert lobby.active_player_id is None


def test_tuple_guards_reject_bare_strings_and_accept_generators(sample_config: GameConfig) -> None:
    for cls in (Hand, Table, Deck):
        for bad_container in ("card-001", b"card-001", bytearray(b"abc"), {"card-001": 1}, {"card-001"}):
            with pytest.raises(TypeError):
                cls(bad_container)  # type: ignore[arg-type]

    for bad_players in ("player-1", bytearray(b"p1"), {"p1": "Alice"}, {"p1"}):
        with pytest.raises(TypeError):
            GameState(config=sample_config, phase=GamePhase.LOBBY, players=bad_players)  # type: ignore[arg-type]

    gen_hand = Hand(Card(f"card-{i:03d}") for i in range(1, 4))  # type: ignore[arg-type]
    assert gen_hand.cards == (Card("card-001"), Card("card-002"), Card("card-003"))


def test_make_state_and_with_hand_overloads_and_errors() -> None:
    default_playing = make_state()
    assert [p.player_id for p in default_playing.players] == ["player-1", "player-2"]
    assert default_playing.active_player_id == "player-1"

    forced_no_active = make_state(active_player_id=None)
    assert forced_no_active.active_player_id is None

    from_2tuples_and_objs = make_state(
        players=[("p-10", "Dana"), Player("p-20", "Eli", Hand((Card("card-099"),)))],
        deck=Deck((Card("card-050"),)),
        table=Table((Card("card-051"),)),
    )
    assert from_2tuples_and_objs.players[0].hand == Hand(())
    assert from_2tuples_and_objs.players[1].hand == Hand((Card("card-099"),))
    assert from_2tuples_and_objs.deck == Deck((Card("card-050"),))
    assert from_2tuples_and_objs.table == Table((Card("card-051"),))

    p0 = from_2tuples_and_objs.players[0]
    assert with_hand(p0, Hand((Card("card-077"),))).hand == Hand((Card("card-077"),))
    s2 = with_hand(from_2tuples_and_objs, "p-10", Hand((Card("card-088"),)))
    assert s2.players[0].hand == Hand((Card("card-088"),))

    with pytest.raises(TypeError):
        with_hand(p0, "p-10", ["card-001"])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        with_hand(from_2tuples_and_objs, "p-10")  # missing cards for GameState target
    for bad_cards in ("card-001", b"card-001", {"card-001": 1}, [123]):
        with pytest.raises(TypeError):
            with_hand(p0, bad_cards)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        make_state(players=[("p1", "Alice", ["card-001"], "extra"), ("p2", "Bob")])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        make_state(players=[("p1",), ("p2", "Bob")])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        make_state(players=["ab", "cd"])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        make_state(players=[(123, "Alice"), ("p2", "Bob")])  # type: ignore[list-item]

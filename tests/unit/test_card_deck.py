"""Unit tests for Card attributes and config-defined decks."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.engine.model import Card
from cardy.engine.setup import create_game, start_game
from cardy.networking.serializer import serialize_card


def test_blank_card_to_dict_is_only_card_id() -> None:
    card = Card("card-001")
    assert card.to_dict() == {"card_id": "card-001"}
    assert dict(card.attributes) == {}
    assert card.attribute("rank") is None
    assert card.attribute("rank", "x") == "x"


def test_card_with_attributes_to_dict() -> None:
    card = Card("card-001", {"rank": "10", "suit": "spades"})
    assert card.to_dict() == {"card_id": "card-001", "rank": "10", "suit": "spades"}
    assert card.attribute("rank") == "10"


def test_card_attributes_are_read_only_and_copied() -> None:
    source = {"rank": "3"}
    card = Card("card-001", source)
    source["rank"] = "4"
    assert card.attribute("rank") == "3"
    with pytest.raises(TypeError):
        card.attributes["rank"] = "9"  # type: ignore[index]


def test_card_is_frozen_hashable_and_comparable() -> None:
    a = Card("card-001", {"rank": "3"})
    b = Card("card-001", {"rank": "3"})
    assert a == b
    assert hash(a) == hash(b)
    assert a != Card("card-001", {"rank": "4"})
    with pytest.raises(AttributeError):
        a.card_id = "x"  # type: ignore[misc]


@pytest.mark.parametrize(
    "attrs, exc",
    [
        ({"card_id": "x"}, ValueError),
        ({"rank": 3}, TypeError),
        ({"": "x"}, TypeError),
        ("rank", TypeError),
    ],
)
def test_invalid_attributes_rejected(attrs: object, exc: type[Exception]) -> None:
    with pytest.raises(exc):
        Card("card-001", attrs)  # type: ignore[arg-type]


# --- 52-card JSON deck setup (#64) ---

_RANKS = ["3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A", "2"]
_SUITS = ["clubs", "diamonds", "hearts", "spades"]


def _config_52(**extra: object) -> GameConfig:
    data: dict[str, object] = {
        "deck_size": 52,
        "initial_hand_size": 13,
        "min_players": 2,
        "max_players": 4,
        "deck": [{"rank": r, "suit": s} for s in _SUITS for r in _RANKS],
    }
    data.update(extra)
    return GameConfig.from_dict(data)


def test_52_card_deck_is_created_in_order_with_unique_ids() -> None:
    state = create_game(_config_52())
    cards = state.deck.cards
    assert len(cards) == 52
    ids = [c.card_id for c in cards]
    assert len(set(ids)) == 52
    assert ids[0] == "card-001" and ids[-1] == "card-052"
    assert not any(i.isdigit() for i in ids)
    assert len({(c.attribute("rank"), c.attribute("suit")) for c in cards}) == 52


def test_52_card_deck_deals_four_hands_of_13() -> None:
    state = create_game(_config_52())
    players = [(f"p-{i}", f"P{i}") for i in range(1, 5)]
    started = start_game(state, players, random.Random(3))
    assert [len(p.hand.cards) for p in started.players] == [13] * 4
    assert len(started.deck.cards) == 0
    dealt = {c.card_id for p in started.players for c in p.hand.cards}
    assert len(dealt) == 52


def test_52_card_deal_is_reproducible() -> None:
    players = [("p-1", "A"), ("p-2", "B")]
    one = start_game(create_game(_config_52()), players, random.Random(9))
    two = start_game(create_game(_config_52()), players, random.Random(9))
    assert one == two


def test_cards_serialize_with_attributes() -> None:
    card = create_game(_config_52()).deck.cards[0]
    assert serialize_card(card) == {"card_id": "card-001", "rank": "3", "suit": "clubs"}


def test_card_attributes_cannot_be_mutated_after_setup() -> None:
    card = create_game(_config_52()).deck.cards[0]
    with pytest.raises(TypeError):
        card.attributes["rank"] = "A"  # type: ignore[index]


def test_invalid_deck_configs_are_rejected() -> None:
    with pytest.raises(InvalidConfigError):
        _config_52(deck_size=51)
    with pytest.raises(InvalidConfigError):
        _config_52(deck=[{"rank": "3"}] * 51 + [{"suit": "x"}])
    with pytest.raises(InvalidConfigError):
        _config_52(deck=[{"card_id": "x"}] * 52)


def test_sample_config_still_builds_blank_cards() -> None:
    path = Path(__file__).resolve().parents[2] / "configs" / "sample.json"
    cfg = GameConfig.from_json_file(path)
    assert cfg.deck is None
    state = create_game(cfg)
    assert all(c.to_dict() == {"card_id": c.card_id} for c in state.deck.cards)
    assert json.loads(path.read_text(encoding="utf-8")).get("deck") is None


# --- copy / pickle round-trips -------------------------------------------------


def _round_trips(obj):
    import copy
    import pickle

    return [copy.copy(obj), copy.deepcopy(obj), pickle.loads(pickle.dumps(obj))]


@pytest.mark.parametrize(
    "card", [Card("card-001"), Card("card-002", {"rank": "10", "suit": "spades"})]
)
def test_card_copy_and_pickle_round_trip(card):
    for clone in _round_trips(card):
        assert clone == card
        assert hash(clone) == hash(card)
        with pytest.raises(TypeError):
            clone.attributes["x"] = "y"


def test_game_config_copy_and_pickle_round_trip():
    config = GameConfig(
        deck_size=4,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        deck=[{"rank": str(i)} for i in range(4)],
        hooks={"validate_action": "cardy.games.president:validate_action"},
    )
    for clone in _round_trips(config):
        assert clone == config
        assert hash(clone) == hash(config)
        with pytest.raises(TypeError):
            clone.hooks["x"] = "y"
    plain = GameConfig(deck_size=4, initial_hand_size=1, min_players=2, max_players=2)
    for clone in _round_trips(plain):
        assert clone == plain


def test_game_state_copy_and_pickle_round_trip():
    config = GameConfig(
        deck_size=4,
        initial_hand_size=1,
        min_players=2,
        max_players=2,
        deck=[{"rank": str(i)} for i in range(4)],
    )
    state = create_game(config)
    for clone in _round_trips(state):
        assert clone == state

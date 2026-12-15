"""configs/president.json: standard 52-card deck and President hooks (#76)."""

from __future__ import annotations

from pathlib import Path

from cardy.contracts.config import GameConfig
from cardy.engine.hooks import load_hooks
from cardy.games import president

CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "president.json"
RANKS = {"2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"}
SUITS = {"clubs", "diamonds", "hearts", "spades"}


def load() -> GameConfig:
    return GameConfig.from_json_file(CONFIG_PATH)


def test_loads_with_dealing_settings() -> None:
    config = load()
    assert config.game_name == "president"
    assert config.deck_size == 52
    assert config.initial_hand_size == 13
    assert (config.min_players, config.max_players) == (2, 4)
    assert config.end_condition == "empty_hand"
    assert config.max_turns is None
    assert config.shuffle_seed is None


def test_deck_is_52_unique_rank_suit_pairs() -> None:
    deck = load().deck
    assert deck is not None and len(deck) == 52
    pairs = {(c["rank"], c["suit"]) for c in deck}
    assert len(pairs) == 52
    assert {r for r, _ in pairs} == RANKS
    assert {s for _, s in pairs} == SUITS


def test_every_rank_and_suit_is_a_string() -> None:
    for card in load().deck:
        assert set(card) == {"rank", "suit"}
        assert isinstance(card["rank"], str) and card["rank"]
        assert isinstance(card["suit"], str) and card["suit"]


def test_suit_first_letters_are_distinct() -> None:
    assert len({s[0].upper() for s in SUITS}) == 4


def test_hooks_load_via_load_hooks() -> None:
    hooks = load_hooks(load())
    assert hooks.validate_action is president.validate_action
    assert hooks.apply_action is president.apply_action
    assert hooks.next_turn is president.next_turn
    assert hooks.on_player_removed is president.on_player_removed
    assert load().hooks is not None and "check_end" not in load().hooks


def test_config_round_trips() -> None:
    config = load()
    assert GameConfig.from_dict(config.to_dict()) == config

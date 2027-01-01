"""configs/president.json: standard 52-card deck and President rules (#76, #135)."""

from __future__ import annotations

from pathlib import Path

from cardy.contracts.config import GameConfig
from cardy.interpreter.runtime import RuleInterpreter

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


def test_has_no_hooks() -> None:
    assert not load().hooks


def test_card_display_has_the_slots_badge_and_colors() -> None:
    display = load().to_dict()["card_display"]
    assert display["corner_template"] == "{rank}"
    assert display["center_template"] == "{suit}"
    assert display["short_template"] == "{rank}{suit}"
    assert display["label_template"] == "{rank} of {suit}"
    assert display["symbol_maps"] == {
        "suit": {"clubs": "♣", "diamonds": "♦", "hearts": "♥", "spades": "♠"}
    }
    assert display["accent_attr"] == "suit"
    assert display["accent_colors"] == {
        "hearts": "#99221e",
        "diamonds": "#99221e",
        "clubs": "#1e1915",
        "spades": "#1e1915",
    }
    assert display["badge_map"] == {"rank": {"2": "CLEAR"}}


def test_rules_load_with_ranks_actions_and_trigger() -> None:
    rules = RuleInterpreter(load()).rules
    assert list(rules["orderings"]["ranks"]) == [
        "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A",
    ]
    assert dict(rules["vars"]) == {"round_holder": None}
    assert rules["turn"]["skip_tagged"] == "passed"
    assert set(rules["actions"]) == {"play", "pass"}
    play, pass_ = rules["actions"]["play"], rules["actions"]["pass"]
    assert (play["label"], play["min_cards"], play["max_cards"]) == ("Play", 1, 1)
    assert pass_["label"] == "Pass"
    assert pass_["counts_as_turn"] is False
    assert rules["triggers"]["on_player_removed"]
    assert dict(rules["public_state_view"]) == {
        "round_holder": "player_name(vars.round_holder)"
    }


def test_config_round_trips() -> None:
    config = load()
    assert GameConfig.from_dict(config.to_dict()) == config

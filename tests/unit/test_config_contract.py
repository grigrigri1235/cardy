"""Unit tests for GameConfig contract and JSON validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError


def test_from_dict_valid_with_default_game_name() -> None:
    cfg = GameConfig.from_dict(
        {
            "deck_size": 40,
            "initial_hand_size": 5,
            "min_players": 2,
            "max_players": 6,
        }
    )
    assert cfg.deck_size == 40
    assert cfg.initial_hand_size == 5
    assert cfg.min_players == 2
    assert cfg.max_players == 6
    assert cfg.game_name == "cardy"


def test_from_dict_valid_with_custom_game_name_and_boundary_deck() -> None:
    cfg = GameConfig.from_dict(
        {
            "deck_size": 10,
            "initial_hand_size": 5,
            "min_players": 2,
            "max_players": 2,
            "game_name": "MiniCardy",
        }
    )
    assert cfg.game_name == "MiniCardy"
    assert cfg.to_dict() == {
        "deck_size": 10,
        "initial_hand_size": 5,
        "min_players": 2,
        "max_players": 2,
        "game_name": "MiniCardy",
        "end_condition": "empty_hand",
        "max_turns": None,
        "shuffle_seed": None,
    }


def test_from_json_file_valid(sample_config_file: Path, sample_config: GameConfig) -> None:
    loaded = GameConfig.from_json_file(sample_config_file)
    assert loaded == sample_config


@pytest.mark.parametrize(
    "missing_key",
    ["deck_size", "initial_hand_size", "min_players", "max_players"],
)
def test_from_dict_missing_required_field_raises(
    valid_config_dict: dict[str, Any], missing_key: str
) -> None:
    data = dict(valid_config_dict)
    del data[missing_key]
    with pytest.raises(InvalidConfigError, match="Missing required config field"):
        GameConfig.from_dict(data)


@pytest.mark.parametrize("bad_input", [None, [], "string", 123])
def test_from_dict_non_mapping_raises(bad_input: Any) -> None:
    with pytest.raises(InvalidConfigError, match="mapping"):
        GameConfig.from_dict(bad_input)


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("deck_size", 0),
        ("deck_size", -5),
        ("deck_size", True),
        ("deck_size", "52"),
        ("deck_size", 52.0),
        ("initial_hand_size", 0),
        ("initial_hand_size", False),
        ("min_players", 1),
        ("min_players", 0),
        ("max_players", 0),
        ("game_name", ""),
        ("game_name", "   "),
        ("game_name", 42),
    ],
)
def test_from_dict_invalid_field_values_raise(
    valid_config_dict: dict[str, Any], field_name: str, bad_value: Any
) -> None:
    data = dict(valid_config_dict)
    data[field_name] = bad_value
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(data)


def test_max_players_less_than_min_players_raises(
    valid_config_dict: dict[str, Any],
) -> None:
    data = dict(valid_config_dict)
    data["min_players"] = 4
    data["max_players"] = 3
    with pytest.raises(InvalidConfigError, match="max_players"):
        GameConfig.from_dict(data)


def test_initial_hand_times_min_players_exceeds_deck_size_raises(
    valid_config_dict: dict[str, Any],
) -> None:
    data = dict(valid_config_dict)
    data["deck_size"] = 9
    data["initial_hand_size"] = 5
    data["min_players"] = 2
    with pytest.raises(InvalidConfigError, match="exceeds deck_size"):
        GameConfig.from_dict(data)


def test_from_json_file_missing_file_raises(tmp_path: Path) -> None:
    missing_path = tmp_path / "does_not_exist.json"
    with pytest.raises(InvalidConfigError, match="Unable to read"):
        GameConfig.from_json_file(missing_path)


def test_from_json_file_malformed_json_raises(tmp_path: Path) -> None:
    bad_file = tmp_path / "broken.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(InvalidConfigError, match="invalid JSON"):
        GameConfig.from_json_file(bad_file)


def test_from_json_file_non_object_json_raises(tmp_path: Path) -> None:
    list_file = tmp_path / "array.json"
    list_file.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(InvalidConfigError, match="mapping"):
        GameConfig.from_json_file(list_file)


def test_end_rule_fields_default_when_omitted(valid_config_dict: dict[str, Any]) -> None:
    cfg = GameConfig.from_dict(valid_config_dict)
    assert cfg.end_condition == "empty_hand"
    assert cfg.max_turns is None
    assert cfg.shuffle_seed is None


def test_from_dict_reads_end_rule_fields(valid_config_dict: dict[str, Any]) -> None:
    data = dict(valid_config_dict)
    data.update({"end_condition": "empty_hand", "max_turns": 200, "shuffle_seed": 7})
    cfg = GameConfig.from_dict(data)
    assert cfg.end_condition == "empty_hand"
    assert cfg.max_turns == 200
    assert cfg.shuffle_seed == 7


def test_from_dict_accepts_explicit_null_max_turns_and_shuffle_seed(
    valid_config_dict: dict[str, Any],
) -> None:
    data = dict(valid_config_dict)
    data.update({"max_turns": None, "shuffle_seed": None})
    cfg = GameConfig.from_dict(data)
    assert cfg.max_turns is None
    assert cfg.shuffle_seed is None


@pytest.mark.parametrize("seed", [0, -3, 2**40])
def test_shuffle_seed_accepts_any_int(valid_config_dict: dict[str, Any], seed: int) -> None:
    data = dict(valid_config_dict)
    data["shuffle_seed"] = seed
    assert GameConfig.from_dict(data).shuffle_seed == seed


def test_positional_field_order_is_unchanged() -> None:
    cfg = GameConfig(52, 5, 2, 4, "positional")
    assert cfg.max_players == 4
    assert cfg.game_name == "positional"
    assert cfg.end_condition == "empty_hand"


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("end_condition", "last_player_standing"),
        ("end_condition", ""),
        ("end_condition", None),
        ("end_condition", 1),
        ("max_turns", 0),
        ("max_turns", -1),
        ("max_turns", True),
        ("max_turns", "200"),
        ("max_turns", 2.0),
        ("shuffle_seed", True),
        ("shuffle_seed", False),
        ("shuffle_seed", "7"),
        ("shuffle_seed", 1.5),
    ],
)
def test_invalid_end_rule_field_values_raise(
    valid_config_dict: dict[str, Any], field_name: str, bad_value: Any
) -> None:
    data = dict(valid_config_dict)
    data[field_name] = bad_value
    with pytest.raises(InvalidConfigError, match=field_name):
        GameConfig.from_dict(data)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"end_condition": "most_cards"},
        {"max_turns": 0},
        {"max_turns": True},
        {"shuffle_seed": "7"},
        {"shuffle_seed": True},
    ],
)
def test_constructor_validates_end_rule_fields(kwargs: dict[str, Any]) -> None:
    with pytest.raises(InvalidConfigError):
        GameConfig(deck_size=52, initial_hand_size=5, min_players=2, max_players=4, **kwargs)


def test_from_dict_unknown_key_raises(valid_config_dict: dict[str, Any]) -> None:
    data = dict(valid_config_dict)
    data["max_turn"] = 10
    data["first_player"] = "host"
    with pytest.raises(InvalidConfigError, match="Unknown config field") as exc_info:
        GameConfig.from_dict(data)
    assert "first_player" in str(exc_info.value)
    assert "max_turn" in str(exc_info.value)


def test_from_json_file_unknown_key_raises(
    tmp_path: Path, valid_config_dict: dict[str, Any]
) -> None:
    data = dict(valid_config_dict)
    data["hand_size"] = 5
    cfg_file = tmp_path / "typo.json"
    cfg_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(InvalidConfigError, match="Unknown config field"):
        GameConfig.from_json_file(cfg_file)


def test_to_dict_round_trips_through_from_dict() -> None:
    cfg = GameConfig(
        deck_size=40,
        initial_hand_size=4,
        min_players=2,
        max_players=5,
        game_name="RoundTrip",
        end_condition="empty_hand",
        max_turns=120,
        shuffle_seed=99,
    )
    as_dict = cfg.to_dict()
    assert json.loads(json.dumps(as_dict)) == as_dict
    assert GameConfig.from_dict(as_dict) == cfg


def test_initial_hand_times_max_players_exceeds_deck_size_raises(
    valid_config_dict: dict[str, Any],
) -> None:
    data = dict(valid_config_dict)
    data["deck_size"] = 19
    data["initial_hand_size"] = 5
    data["min_players"] = 2
    data["max_players"] = 4
    with pytest.raises(InvalidConfigError, match="max_players.*exceeds deck_size"):
        GameConfig.from_dict(data)


def test_initial_hand_times_max_players_equal_to_deck_size_is_valid(
    valid_config_dict: dict[str, Any],
) -> None:
    data = dict(valid_config_dict)
    data["deck_size"] = 20
    data["initial_hand_size"] = 5
    data["max_players"] = 4
    assert GameConfig.from_dict(data).deck_size == 20

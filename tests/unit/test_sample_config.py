"""Unit tests for the shipped sample game configuration (configs/sample.json)."""

from __future__ import annotations

import json
from pathlib import Path

from cardy.contracts.config import GameConfig

SAMPLE_CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "sample.json"


def test_sample_config_loads_and_validates() -> None:
    cfg = GameConfig.from_json_file(SAMPLE_CONFIG_PATH)
    assert cfg == GameConfig(
        deck_size=52,
        initial_hand_size=5,
        min_players=2,
        max_players=4,
        game_name="cardy",
        end_condition="empty_hand",
        max_turns=None,
        shuffle_seed=None,
    )


def test_sample_config_documents_every_field() -> None:
    raw = json.loads(SAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
    cfg = GameConfig.from_json_file(SAMPLE_CONFIG_PATH)
    assert raw == cfg.to_dict()

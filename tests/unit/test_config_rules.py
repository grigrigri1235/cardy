"""Unit tests for the opaque ``rules`` field of GameConfig."""

from __future__ import annotations

import copy
import pickle
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError


def _base(**extra: Any) -> dict[str, Any]:
    return {
        "deck_size": 10,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 4,
        **extra,
    }


def _rules() -> dict[str, Any]:
    return {"actions": {"go": {"effects": [{"do": "x"}]}}, "other": None}


def test_rules_is_optional() -> None:
    for data in (_base(), _base(rules=None)):
        cfg = GameConfig.from_dict(data)
        assert cfg.rules is None
        assert "rules" not in cfg.to_dict()


def test_rules_is_deep_frozen_and_not_checked_inside() -> None:
    source = _rules()
    cfg = GameConfig.from_dict(_base(rules=source))
    source["actions"]["go"]["effects"].clear()
    assert cfg.rules is not None
    assert cfg.rules["actions"]["go"]["effects"] == ({"do": "x"},)
    with pytest.raises(TypeError):
        cfg.rules["actions"]["go"]["label"] = "y"  # type: ignore[index]
    assert isinstance(hash(cfg), int)


def test_rules_round_trips_as_plain_json_containers() -> None:
    cfg = GameConfig.from_dict(_base(rules=_rules()))
    out = cfg.to_dict()
    assert out["rules"] == _rules()
    assert type(out["rules"]["actions"]["go"]["effects"]) is list
    assert GameConfig.from_dict(out) == cfg
    assert pickle.loads(pickle.dumps(cfg)) == cfg
    assert copy.deepcopy(cfg) == cfg


@pytest.mark.parametrize("rules", [[], "x", 3, True])
def test_rules_must_be_object(rules: Any) -> None:
    with pytest.raises(InvalidConfigError, match="'rules' must be an object or null"):
        GameConfig.from_dict(_base(rules=rules))

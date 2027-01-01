"""Unit tests for the ``card_display`` field of GameConfig."""

from __future__ import annotations

import copy
import pickle
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError

_DECK = [{"kind": "a", "tone": "x"}, {"mark": "w"}]


def _data(display: Any, deck: Any = _DECK) -> dict[str, Any]:
    return {
        "deck_size": 2,
        "initial_hand_size": 1,
        "min_players": 2,
        "max_players": 2,
        "deck": deck,
        "card_display": display,
    }


_FULL: dict[str, Any] = {
    "corner_template": "{kind}",
    "center_template": "{mark}",
    "short_template": "{kind} {tone}",
    "label_template": "{kind} of {tone}",
    "display_maps": {"kind": {"a": "A", "unused": "U"}},
    "center_maps": {"mark": {"w": "*"}},
    "symbol_maps": {"tone": {"x": "+"}},
    "accent_attr": "tone",
    "accent_colors": {"x": "#99221e", "default": "#ABCDEF"},
    "badge_map": {"kind": {"a": "ONE"}, "mark": {"w": ["TWO", "THREE"]}},
}


def test_card_display_is_optional() -> None:
    cfg = GameConfig.from_dict(_data(None))
    assert cfg.card_display is None
    assert "card_display" not in cfg.to_dict()


def test_full_card_display_is_frozen_and_round_trips() -> None:
    source = copy.deepcopy(_FULL)
    cfg = GameConfig.from_dict(_data(source))
    source["accent_colors"].clear()
    assert cfg.card_display is not None
    assert cfg.card_display["badge_map"]["mark"]["w"] == ("TWO", "THREE")
    with pytest.raises(TypeError):
        cfg.card_display["accent_colors"]["x"] = "#000000"  # type: ignore[index]
    assert cfg.to_dict()["card_display"] == _FULL
    assert GameConfig.from_dict(cfg.to_dict()) == cfg
    assert pickle.loads(pickle.dumps(cfg)) == cfg
    assert copy.deepcopy(cfg) == cfg
    assert isinstance(hash(cfg), int)


@pytest.mark.parametrize("display", [{}, {"accent_colors": {"default": "#000000"}}])
def test_minimal_card_display_accepted(display: dict[str, Any]) -> None:
    assert GameConfig.from_dict(_data(display, deck=None)).card_display == display


@pytest.mark.parametrize(
    "display, match",
    [
        ([], "'card_display' must be an object or null"),
        ({"title": "x"}, "unknown key"),
        ({"corner_template": 3}, "corner_template must be a non-empty string"),
        ({"label_template": ""}, "label_template must be a non-empty string"),
        ({"center_template": None}, "center_template must be a non-empty string"),
        ({"display_maps": []}, "display_maps must be an object"),
        ({"center_maps": {"kind": "x"}}, r"center_maps\.kind must be an object"),
        ({"symbol_maps": {"kind": {"a": ""}}}, r"symbol_maps\.kind\.a must be a non-empty"),
        ({"display_maps": {"kind": {"": "A"}}}, "display_maps.kind has an empty"),
        ({"display_maps": {"kind": {"a": ["A"]}}}, "must be a non-empty string"),
        ({"badge_map": {"kind": {"a": []}}}, r"badge_map\.kind\.a"),
        ({"badge_map": {"kind": {"a": ["A", ""]}}}, r"badge_map\.kind\.a"),
        ({"badge_map": {"kind": {"a": 1}}}, r"badge_map\.kind\.a"),
        ({"accent_attr": "", "accent_colors": {"x": "#000000"}}, "accent_attr must be"),
        ({"accent_attr": "kind", "accent_colors": []}, "accent_colors must be an object"),
        ({"accent_colors": {"default": "red"}}, "#rrggbb"),
        ({"accent_colors": {"default": "#000000\n"}}, "#rrggbb"),
        ({"accent_colors": {"default": "#00000"}}, "#rrggbb"),
        ({"accent_colors": {"default": "#00000g"}}, "#rrggbb"),
        ({"accent_colors": {"default": 0}}, "#rrggbb"),
        ({"corner_template": "{nope}"}, "'nope'"),
        ({"center_template": "{nope}"}, "'nope'"),
        ({"short_template": "{nope}"}, "'nope'"),
        ({"label_template": "{kind} {nope}"}, "'nope'"),
        ({"display_maps": {"nope": {}}}, "'nope'"),
        ({"center_maps": {"nope": {}}}, "'nope'"),
        ({"symbol_maps": {"nope": {}}}, "'nope'"),
        ({"badge_map": {"nope": {}}}, "'nope'"),
        ({"accent_attr": "nope", "accent_colors": {"x": "#000000"}}, "'nope'"),
        ({"corner_template": "{kind"}, "stray"),
        ({"corner_template": "{kind}}"}, "stray"),
        ({"corner_template": "{}"}, "stray"),
        ({"accent_attr": "kind"}, "together"),
        ({"accent_colors": {"x": "#000000"}}, "together"),
        ({"accent_colors": {"x": "#000000", "default": "#000000"}}, "together"),
        ({"accent_colors": {}}, "together"),
    ],
)
def test_bad_card_display_rejected(display: Any, match: str) -> None:
    with pytest.raises(InvalidConfigError, match=match):
        GameConfig.from_dict(_data(display))


def test_blank_deck_has_no_attributes_to_reference() -> None:
    with pytest.raises(InvalidConfigError, match="'kind'"):
        GameConfig.from_dict(_data({"corner_template": "{kind}"}, deck=None))

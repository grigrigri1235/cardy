"""Unit tests for the deck and hooks extension of GameConfig."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest

from cardy.contracts.config import HOOK_NAMES, GameConfig
from cardy.contracts.errors import InvalidConfigError


def _base(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "deck_size": 10,
        "initial_hand_size": 2,
        "min_players": 2,
        "max_players": 4,
    }
    data.update(extra)
    return data


def test_hook_names_are_pinned() -> None:
    assert HOOK_NAMES == (
        "validate_action",
        "apply_action",
        "next_turn",
        "check_end",
        "on_player_removed",
    )


def test_blank_config_has_no_deck_or_hooks() -> None:
    cfg = GameConfig.from_dict(_base())
    assert cfg.deck is None
    assert cfg.hooks is None


def test_hooks_accepted_and_read_only() -> None:
    cfg = GameConfig.from_dict(
        _base(hooks={"validate_action": "cardy.games.president:validate_action"})
    )
    assert cfg.hooks == {"validate_action": "cardy.games.president:validate_action"}
    assert isinstance(cfg.hooks, MappingProxyType)
    with pytest.raises(TypeError):
        cfg.hooks["check_end"] = "a:b"  # type: ignore[index]


def test_all_hook_names_accepted() -> None:
    cfg = GameConfig.from_dict(_base(hooks={name: "pkg.mod:fn" for name in HOOK_NAMES}))
    assert set(cfg.hooks or {}) == set(HOOK_NAMES)


def test_unknown_hook_name_rejected() -> None:
    with pytest.raises(InvalidConfigError, match="Unknown hook name"):
        GameConfig.from_dict(_base(hooks={"bogus": "pkg:fn"}))


@pytest.mark.parametrize(
    "path", ["", "nocolon", "pkg:", ":fn", "pkg.mod:fn:x", "1pkg:fn", "pkg mod:fn", 5, None]
)
def test_bad_hook_path_rejected(path: Any) -> None:
    with pytest.raises(InvalidConfigError, match="module.path:callable"):
        GameConfig.from_dict(_base(hooks={"check_end": path}))


@pytest.mark.parametrize("hooks", ["x", ["a"], 3])
def test_hooks_must_be_object(hooks: Any) -> None:
    with pytest.raises(InvalidConfigError, match="'hooks' must be an object"):
        GameConfig.from_dict(_base(hooks=hooks))


def test_deck_accepted_and_read_only() -> None:
    deck = [{"rank": "3", "suit": "hearts"}, {"rank": "4", "suit": "hearts"}]
    cfg = GameConfig.from_dict(_base(deck=deck, deck_size=2, initial_hand_size=1, max_players=2))
    assert cfg.deck is not None
    assert tuple(dict(c) for c in cfg.deck) == tuple(deck)
    assert isinstance(cfg.deck, tuple)
    assert all(isinstance(c, MappingProxyType) for c in cfg.deck)
    deck[0]["rank"] = "9"
    assert cfg.deck[0]["rank"] == "3"
    with pytest.raises(TypeError):
        cfg.deck[0]["rank"] = "9"  # type: ignore[index]


def test_config_with_deck_and_hooks_is_hashable() -> None:
    cfg = GameConfig.from_dict(
        _base(
            deck=[{"rank": "3", "suit": "hearts"}, {"rank": "4", "suit": "hearts"}],
            deck_size=2,
            max_players=2,
            initial_hand_size=1,
            hooks={"check_end": "a.b:c"},
        )
    )
    assert isinstance(hash(cfg), int)


@pytest.mark.parametrize(
    "deck, match",
    [
        ("abc", "must be a list"),
        ({"rank": "3"}, "must be a list"),
        ([], "must not be empty"),
        (["3"], "must be an object"),
        ([{}], "must not be empty"),
        ([{"rank": 3}], "non-empty string"),
        ([{"rank": ""}], "non-empty string"),
        ([{"rank": "  "}], "non-empty string"),
        ([{"rank": None}], "non-empty string"),
        ([{"": "x"}], "invalid attribute name"),
        ([{"card_id": "card-001"}], "must not define 'card_id'"),
    ],
)
def test_bad_deck_rejected(deck: Any, match: str) -> None:
    with pytest.raises(InvalidConfigError, match=match):
        GameConfig.from_dict(_base(deck=deck))


def test_deck_cards_may_have_different_attribute_names() -> None:
    deck = [{"rank": "3", "suit": "hearts"}, {"value": "wild"}]
    cfg = GameConfig.from_dict(_base(deck=deck, deck_size=2, initial_hand_size=1, max_players=2))
    assert cfg.to_dict()["deck"] == deck


def _groups_config(groups: Any, deck_size: int = 12) -> GameConfig:
    return GameConfig.from_dict(
        _base(deck={"groups": groups}, deck_size=deck_size, initial_hand_size=1, max_players=2)
    )


def test_deck_groups_expand_in_order() -> None:
    cfg = _groups_config(
        [
            {"for_each": {"a": ["1", "2"], "b": ["x", "y"]}, "copies": 2},
            {"attributes": {"b": "w"}, "copies": 4},
        ]
    )
    expected = [
        {"a": a, "b": b}
        for a, b in ["1x", "1x", "1y", "1y", "2x", "2x", "2y", "2y"]
    ] + [{"b": "w"}] * 4
    assert cfg.to_dict()["deck"] == expected
    assert [dict(card) for card in cfg.deck or ()] == expected
    assert GameConfig.from_dict(cfg.to_dict()) == cfg


def test_deck_group_combines_attributes_with_for_each_and_defaults_to_one_copy() -> None:
    cfg = _groups_config([{"attributes": {"k": "z"}, "for_each": {"a": ["1", "2"]}}], 2)
    assert cfg.to_dict()["deck"] == [{"k": "z", "a": "1"}, {"k": "z", "a": "2"}]


@pytest.mark.parametrize(
    "deck, match",
    [
        ({"groups": [], "x": 1}, "must be a list"),
        ({"groups": []}, "non-empty list"),
        ({"groups": {}}, "non-empty list"),
        ({"groups": ["a"]}, r"groups\[0\] must be an object"),
        ({"groups": [{"attributes": {"a": "1"}, "count": 2}]}, "unknown key"),
        ({"groups": [{"copies": 2}]}, "'attributes' or 'for_each'"),
        ({"groups": [{"attributes": {}}]}, "non-empty object"),
        ({"groups": [{"attributes": None}]}, "non-empty object"),
        ({"groups": [{"for_each": []}]}, "non-empty object"),
        ({"groups": [{"attributes": {"": "1"}}]}, "invalid attribute name"),
        ({"groups": [{"attributes": {"a": 1}}]}, "non-empty string"),
        ({"groups": [{"for_each": {"a": "12"}}]}, "non-empty list"),
        ({"groups": [{"for_each": {"a": []}}]}, "non-empty list"),
        ({"groups": [{"for_each": {"a": ["1", " "]}}]}, "non-empty string"),
        ({"groups": [{"for_each": {"a": ["1", "1"]}}]}, "repeats"),
        ({"groups": [{"attributes": {"a": "1"}, "for_each": {"a": ["2"]}}]}, "both"),
        ({"groups": [{"attributes": {"card_id": "1"}}]}, "must not define 'card_id'"),
        ({"groups": [{"for_each": {"card_id": ["1"]}}]}, "must not define 'card_id'"),
        ({"groups": [{"attributes": {"a": "1"}, "copies": 0}]}, "copies"),
        ({"groups": [{"attributes": {"a": "1"}, "copies": True}]}, "copies"),
        ({"groups": [{"attributes": {"a": "1"}, "copies": "2"}]}, "copies"),
        ({"groups": [{"attributes": {"a": "1"}, "copies": 10**12}]}, "must equal the number"),
    ],
)
def test_bad_deck_groups_rejected(deck: Any, match: str) -> None:
    with pytest.raises(InvalidConfigError, match=match):
        GameConfig.from_dict(_base(deck=deck))


def test_deck_size_must_equal_deck_length() -> None:
    deck = [{"rank": "3", "suit": "hearts"}, {"rank": "4", "suit": "hearts"}]
    with pytest.raises(InvalidConfigError, match="must equal the number of cards"):
        GameConfig.from_dict(_base(deck=deck, deck_size=3, initial_hand_size=1, max_players=2))


def _full_deck() -> list[dict[str, str]]:
    ranks = ["3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A", "2"]
    suits = ["clubs", "diamonds", "hearts", "spades"]
    return [{"rank": r, "suit": s} for s in suits for r in ranks]


def test_52_card_deck_loads() -> None:
    cfg = GameConfig.from_dict(
        _base(deck=_full_deck(), deck_size=52, initial_hand_size=13, max_players=4)
    )
    assert cfg.deck is not None
    assert len(cfg.deck) == 52
    assert len({tuple(c.items()) for c in cfg.deck}) == 52


def test_to_dict_omits_deck_and_hooks_when_unset() -> None:
    cfg = GameConfig.from_dict(_base())
    assert "deck" not in cfg.to_dict()
    assert "hooks" not in cfg.to_dict()


def test_round_trip_with_deck_and_hooks() -> None:
    data = _base(
        deck=_full_deck(),
        deck_size=52,
        initial_hand_size=13,
        hooks={"validate_action": "cardy.games.president:validate_action"},
    )
    cfg = GameConfig.from_dict(data)
    out = cfg.to_dict()
    assert out["deck"] == _full_deck()
    assert out["hooks"] == {"validate_action": "cardy.games.president:validate_action"}
    assert type(out["deck"][0]) is dict
    assert type(out["hooks"]) is dict
    assert GameConfig.from_dict(out) == cfg
    assert GameConfig.from_dict(out).to_dict() == out


def test_blank_round_trip_unchanged() -> None:
    cfg = GameConfig.from_dict(_base())
    assert GameConfig.from_dict(cfg.to_dict()) == cfg

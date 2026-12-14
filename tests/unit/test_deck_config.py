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
    cfg = GameConfig.from_dict(_base(deck=deck))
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
        _base(deck=[{"rank": "3", "suit": "hearts"}], hooks={"check_end": "a.b:c"})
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

"""Unit tests for Card attributes and config-defined decks."""

from __future__ import annotations

import pytest

from cardy.engine.model import Card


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

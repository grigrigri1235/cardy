"""The 18 query functions an expression can call.

Every function reads the ``EvalContext`` and its arguments and changes
nothing. Errors raised here carry no position; the evaluator adds it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from cardy.engine.model import Card, Player
from cardy.interpreter.errors import ExpressionEvalError

if TYPE_CHECKING:
    from cardy.interpreter.evaluator import EvalContext


@dataclass(frozen=True)
class QueryFunction:
    """A query and how many arguments it takes, not counting the context."""

    call: Callable[..., object]
    min_args: int
    max_args: int


def values_equal(left: object, right: object) -> bool:
    """``==`` of the expression language: ``bool`` is never equal to ``int``."""
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(map(values_equal, left, right))
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(
            values_equal(value, right[key]) for key, value in left.items()
        )
    return type(left) is type(right) and left == right


def card_value(card: Card, name: str) -> str | None:
    """``card_id`` or an attribute of *card*; ``None`` if the card lacks it."""
    return card.card_id if name == "card_id" else card.attributes.get(name)


def _list(value: object) -> tuple[object, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(value)
    raise ExpressionEvalError("expected a list")


def _cards(value: object) -> tuple[Card, ...]:
    items = _list(value)
    if not all(isinstance(item, Card) for item in items):
        raise ExpressionEvalError("expected a list of cards")
    return items


def _string(value: object) -> str:
    if isinstance(value, str):
        return value
    raise ExpressionEvalError("expected a string")


def _find(context: EvalContext, player_id: object) -> Player | None:
    if player_id is None:
        return None
    wanted = _string(player_id)
    return next((p for p in context.players if p.player_id == wanted), None)


def _order_index(context: EvalContext, ordering: object, value: object) -> int | None:
    name = _string(ordering)
    if name not in context.orderings:
        raise ExpressionEvalError(f"unknown ordering '{name}'")
    for index, item in enumerate(context.orderings[name]):
        if values_equal(item, value):
            return index
    return None


def _in_ordering(context: EvalContext, ordering: object, value: object) -> bool:
    return _order_index(context, ordering, value) is not None


def _count(context: EvalContext, items: object) -> int:
    return len(_list(items))


def _first(context: EvalContext, items: object) -> object:
    values = _list(items)
    return values[0] if values else None


def _last(context: EvalContext, items: object) -> object:
    values = _list(items)
    return values[-1] if values else None


def _without(context: EvalContext, items: object, unwanted: object) -> tuple[object, ...]:
    return tuple(item for item in _list(items) if not values_equal(item, unwanted))


def _players_with_tag(context: EvalContext, tag: object) -> tuple[str, ...]:
    wanted = _string(tag)
    return tuple(p.player_id for p in context.players if wanted in p.tags)


def _players_without_tag(context: EvalContext, tag: object) -> tuple[str, ...]:
    unwanted = _string(tag)
    return tuple(p.player_id for p in context.players if unwanted not in p.tags)


def _has_tag(context: EvalContext, player_id: object, tag: object) -> bool:
    wanted = _string(tag)
    player = _find(context, player_id)
    return player is not None and wanted in player.tags


def _player_exists(context: EvalContext, player_id: object) -> bool:
    return _find(context, player_id) is not None


def _next_player_id(context: EvalContext, player_id: object, *skip_tag: object) -> str | None:
    skipped = _string(skip_tag[0]) if skip_tag else None
    player = _find(context, player_id)
    seats = context.players
    step = context.turn_direction
    if player is not None:
        start = seats.index(player) + step
    elif context.removed_seat is not None and context.removed_seat[0] == player_id and seats:
        # The seats after the gap have moved down by one.
        gap = context.removed_seat[1]
        start = gap if step == 1 else gap - 1
    else:
        return None
    walk = [seats[(start + step * i) % len(seats)] for i in range(len(seats))]
    for candidate in walk:
        if skipped is None or skipped not in candidate.tags:
            return candidate.player_id
    return walk[0].player_id


def _hand_size(context: EvalContext, player_id: object) -> int | None:
    player = _find(context, player_id)
    return None if player is None else len(player.hand)


def _player_name(context: EvalContext, player_id: object) -> str | None:
    player = _find(context, player_id)
    return None if player is None else player.username


def _all_equal(context: EvalContext, items: object, *attribute: object) -> bool:
    if attribute:
        name = _string(attribute[0])
        values: tuple[object, ...] = tuple(card_value(card, name) for card in _cards(items))
    else:
        values = _list(items)
    return all(values_equal(values[0], value) for value in values[1:])


def _matches(cards: object, attribute: object, value: object) -> list[bool]:
    name = _string(attribute)
    allowed = value if isinstance(value, (list, tuple)) else (value,)
    # A card value is a string or None. Keeping the type beside the value gives
    # the same matches as ``values_equal``.
    wanted = {(type(item), item) for item in allowed if item is None or isinstance(item, str)}
    values = (card_value(card, name) for card in _cards(cards))
    return [(type(found), found) in wanted for found in values]


def _any_card(context: EvalContext, cards: object, attribute: object, value: object) -> bool:
    return any(_matches(cards, attribute, value))


def _all_cards(context: EvalContext, cards: object, attribute: object, value: object) -> bool:
    return all(_matches(cards, attribute, value))


def _ints(items: object) -> tuple[int, ...]:
    values = _list(items)
    if not all(type(value) is int for value in values):
        raise ExpressionEvalError("expected a list of ints")
    return values


def _min_val(context: EvalContext, items: object) -> int | None:
    return min(_ints(items), default=None)


def _max_val(context: EvalContext, items: object) -> int | None:
    return max(_ints(items), default=None)


QUERY_FUNCTIONS: Mapping[str, QueryFunction] = MappingProxyType(
    {
        "order_index": QueryFunction(_order_index, 2, 2),
        "in_ordering": QueryFunction(_in_ordering, 2, 2),
        "count": QueryFunction(_count, 1, 1),
        "first": QueryFunction(_first, 1, 1),
        "last": QueryFunction(_last, 1, 1),
        "without": QueryFunction(_without, 2, 2),
        "players_with_tag": QueryFunction(_players_with_tag, 1, 1),
        "players_without_tag": QueryFunction(_players_without_tag, 1, 1),
        "has_tag": QueryFunction(_has_tag, 2, 2),
        "player_exists": QueryFunction(_player_exists, 1, 1),
        "next_player_id": QueryFunction(_next_player_id, 1, 2),
        "hand_size": QueryFunction(_hand_size, 1, 1),
        "player_name": QueryFunction(_player_name, 1, 1),
        "all_equal": QueryFunction(_all_equal, 1, 2),
        "any_card": QueryFunction(_any_card, 3, 3),
        "all_cards": QueryFunction(_all_cards, 3, 3),
        "min_val": QueryFunction(_min_val, 1, 1),
        "max_val": QueryFunction(_max_val, 1, 1),
    }
)

__all__ = ["QUERY_FUNCTIONS", "QueryFunction", "card_value", "values_equal"]

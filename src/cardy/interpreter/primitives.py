"""The rule blocks ("primitives") that a JSON rule file can use.

Each entry of ``PRIMITIVE_REGISTRY`` describes its arguments and the places
where it may be used, so that the rule file checker and the runner share one
definition. A block changes only the ``run`` it is given.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from cardy.contracts.engine import freeze_custom_state
from cardy.engine.model import Card, Deck, Hand, Table

if TYPE_CHECKING:
    from cardy.interpreter.runtime import BlockRun


@dataclass(frozen=True)
class TurnPlan:
    """Who moves next. ``mode`` is ``"advance"``, ``"repeat"`` or ``"set"``."""

    mode: str = "advance"
    steps: int = 1
    skip_tagged: str | None = None
    target: str | None = None


@dataclass(frozen=True)
class Argument:
    """One argument of a block.

    ``kind`` is ``"name"`` (a plain string) or ``"expr"`` (an expression, or a
    JSON null, bool or int). ``default`` is the JSON value used when the
    argument is left out. For ``"expr"``, ``result`` is the type that fits:
    ``"cards"`` is ``"list"``, a player is ``"string"``, a count is ``"int"``
    and ``"value"`` is null, bool, int or string. ``choices`` limits a name.
    ``declared_in`` is the key of ``rules`` that must declare a name.
    """

    kind: str
    required: bool = False
    default: object = None
    result: str | None = None
    minimum: int | None = None
    choices: tuple[str, ...] = ()
    declared_in: str | None = None


@dataclass(frozen=True)
class Primitive:
    """A block: what it does, what it takes and where it is allowed.

    ``places`` holds some of ``"actions"``, ``"choices"``, ``"setup"``,
    ``"on_cancel"`` and ``"on_player_removed"``.
    """

    run: Callable[[BlockRun], None]
    arguments: Mapping[str, Argument] = field(default_factory=dict)
    places: frozenset[str] = frozenset(
        {"actions", "choices", "setup", "on_cancel", "on_player_removed"}
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "arguments", MappingProxyType(dict(self.arguments)))


# --- cards and variables ------------------------------------------------------


def _pile(run: BlockRun, name: str, player_index: int | None) -> tuple[Card, ...]:
    if name == "hand":
        return run.state.players[player_index].hand.cards
    return run.state.table.cards if name == "table" else run.state.deck.cards


def _set_pile(
    run: BlockRun, name: str, player_index: int | None, cards: tuple[Card, ...]
) -> None:
    if name == "hand":
        run.set_player(player_index, hand=Hand(cards))
    elif name == "table":
        run.state = replace(run.state, table=Table(cards))
    else:
        run.state = replace(run.state, deck=Deck(cards))


def _move_cards(run: BlockRun) -> None:
    source = run.name("from")
    target = run.name("to")
    if source == target:
        raise run.fail("'from' and 'to' must differ", "to")
    player = None
    if "hand" in (source, target) or run.given("player"):
        player = run.player_index()
    cards = run.value("cards")
    if not isinstance(cards, tuple):
        raise run.fail("needs a list of cards", "cards")
    remaining = list(_pile(run, source, player))
    moved = []
    for card in cards:
        index = next(
            (
                i
                for i, held in enumerate(remaining)
                if isinstance(card, Card) and held.card_id == card.card_id
            ),
            None,
        )
        if index is None:
            raise run.fail(f"a card is not in '{source}'", "cards")
        moved.append(remaining.pop(index))
    _set_pile(run, source, player, tuple(remaining))
    _set_pile(run, target, player, _pile(run, target, player) + tuple(moved))


def _clear_pile(run: BlockRun) -> None:
    _set_pile(run, run.name("pile"), None, ())


def _set_var(run: BlockRun) -> None:
    name = run.name("name")
    if name not in run.rules.get("vars", {}):
        raise run.fail(f"unknown variable '{name}'", "name")
    value = run.value("value")
    if value is not None and not isinstance(value, (bool, int, str)):
        raise run.fail("needs null, a bool, an int or a string", "value")
    run.state = replace(run.state, vars={**run.state.vars, name: value})


# --- tags ---------------------------------------------------------------------


def _add_player_tag(run: BlockRun) -> None:
    index = run.player_index()
    tag = run.name("tag")
    tags = run.state.players[index].tags
    if tag not in tags:
        run.set_player(index, tags=tags + (tag,))


def _remove_player_tag(run: BlockRun) -> None:
    index = run.player_index()
    tag = run.name("tag")
    tags = run.state.players[index].tags
    run.set_player(index, tags=tuple(t for t in tags if t != tag))


def _clear_all_player_tags(run: BlockRun) -> None:
    tag = run.name("tag") if run.given("tag") else None
    for index, player in enumerate(run.state.players):
        kept = () if tag is None else tuple(t for t in player.tags if t != tag)
        run.set_player(index, tags=kept)


# --- turn plan ----------------------------------------------------------------


def _repeat_turn(run: BlockRun) -> None:
    run.plan = TurnPlan("repeat")


def _set_turn(run: BlockRun) -> None:
    index = run.player_index()
    run.plan = TurnPlan("set", target=run.state.players[index].player_id)


def _advance_turn(run: BlockRun) -> None:
    count = run.value("count")
    if type(count) is not int or count < 1:
        raise run.fail("needs an int of at least 1", "count")
    if run.given("skip_tagged"):
        skip_tagged = run.name("skip_tagged")
    else:
        skip_tagged = run.rules.get("turn", {}).get("skip_tagged")
    run.plan = TurnPlan("advance", count, skip_tagged)


_PLAYER = Argument("expr", required=True, result="string")
_TAG = Argument("name", required=True)
_PILES = ("hand", "table", "deck")

PRIMITIVE_REGISTRY: Mapping[str, Primitive] = MappingProxyType(
    {
        "move_cards": Primitive(
            _move_cards,
            {
                "cards": Argument("expr", default="cards", result="list"),
                "from": Argument("name", default="hand", choices=_PILES),
                "to": Argument("name", default="table", choices=_PILES),
                "player": Argument("expr", default="player_id", result="string"),
            },
        ),
        "clear_pile": Primitive(
            _clear_pile,
            {"pile": Argument("name", required=True, choices=("table", "deck"))},
        ),
        "set_var": Primitive(
            _set_var,
            {
                "name": Argument("name", required=True, declared_in="vars"),
                "value": Argument("expr", required=True, result="value"),
            },
        ),
        "add_player_tag": Primitive(_add_player_tag, {"player": _PLAYER, "tag": _TAG}),
        "remove_player_tag": Primitive(
            _remove_player_tag, {"player": _PLAYER, "tag": _TAG}
        ),
        "clear_all_player_tags": Primitive(
            _clear_all_player_tags, {"tag": Argument("name")}
        ),
        "repeat_turn": Primitive(
            _repeat_turn, places=frozenset({"actions", "choices"})
        ),
        "set_turn": Primitive(
            _set_turn,
            {"player": _PLAYER},
            places=frozenset({"actions", "choices", "setup", "on_player_removed"}),
        ),
        "advance_turn": Primitive(
            _advance_turn,
            {
                "count": Argument("expr", default=1, result="int", minimum=1),
                # Left out, it is ``rules.turn.skip_tagged``.
                "skip_tagged": Argument("name"),
            },
            places=frozenset({"actions", "choices", "on_player_removed"}),
        ),
    }
)

DEFAULT_RULESET: Mapping[str, object] = freeze_custom_state(
    {
        "actions": {
            "play": {
                "label": "Play",
                "min_cards": 1,
                "max_cards": 1,
                "effects": [{"do": "move_cards"}],
            }
        }
    }
)

__all__ = [
    "DEFAULT_RULESET",
    "PRIMITIVE_REGISTRY",
    "Argument",
    "Primitive",
    "TurnPlan",
]

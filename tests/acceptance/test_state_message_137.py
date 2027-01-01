"""#137: shape and content of the canonical ``STATE_UPDATE`` ."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.engine import GamePhase
from cardy.networking import serializer
from tests.acceptance.t4_harness import (
    Card,
    ScriptedEngine,
    Table,
    frozen,
    make_state,
    public,
    session,
    start,
)

STATE_KEYS = {
    "phase", "game_name", "active_player_id", "winner_id", "you", "players", "table",
    "zones", "public_state", "pending_choice", "last_action",
}
DISPLAY_KEYS = {"corner_label", "center_symbol", "short_label", "label", "accent_hex", "badge_pills"}
PARAMS = {
    "colour": {"type": "option", "options": [{"value": "r", "label": "Red"}]},
    "n": {"type": "integer", "min": 1, "max": 3, "default": 2, "required": False},
}


def payload_for(state: Any, viewer: str = "player-1") -> dict[str, Any]:
    return serializer.serialize_state_for_player(state, viewer)


def _action(**changes: Any) -> Any:
    from cardy.contracts.engine import AvailableAction

    values: dict[str, Any] = {
        "action_type": "play",
        "label": "Play",
        "playable_card_ids": ("HIDID11Z",),
        "min_cards": 1,
        "max_cards": 2,
        "params_schema": PARAMS,
        "kind": "card_selection",
        "style": "primary",
    }
    values.update(changes)
    return AvailableAction(**values)


def _choice(player_id: str = "player-2") -> Any:
    from cardy.contracts.engine import ChoiceOption, PendingChoice

    return PendingChoice(
        choice_id="pick",
        player_id=player_id,
        prompt="Pick one",
        options=(ChoiceOption("HIDVALUEZ", "HIDLABELZ", "#aabbcc"), ChoiceOption("b", "B")),
    )


def _last_action(**changes: Any) -> Any:
    from cardy.contracts.engine import LastAction

    values: dict[str, Any] = {
        "player_id": "player-1",
        "username": "Alice",
        "action_type": "play",
        "cards": (Card("c9", {"a": "9"}),),
        "summary": "Alice: Play",
        "details": frozen({"k": [1, {"deep": [True, None]}]}),
    }
    values.update(changes)
    return LastAction(**values)


def test_state_message_has_exactly_the_documented_keys() -> None:
    state = make_state(table=Table((Card("t1", {"a": "1"}),)))
    payload = payload_for(state)
    assert set(payload) == STATE_KEYS
    assert payload["phase"] == "PLAYING"
    assert payload["game_name"] == "t4-game"
    assert set(payload["you"]) == {"player_id", "username", "hand", "available_actions"}
    for player in payload["players"]:
        assert set(player) == {"player_id", "username", "card_count", "is_active", "tags"}
    assert set(payload["table"]) == {"cards", "top_card", "count"}


def test_cards_are_nested_with_attributes_and_display() -> None:
    state = make_state(table=Table((Card("t1", {"a": "1"}),)))
    payload = payload_for(state)
    for card in [*payload["you"]["hand"], *payload["table"]["cards"], payload["table"]["top_card"]]:
        assert set(card) == {"card_id", "attributes", "display"}
        assert set(card["display"]) == DISPLAY_KEYS
    assert payload["you"]["hand"][0]["attributes"] == {"face": "HIDFACE11Z"}


def test_player_tags_are_listed() -> None:
    state = make_state()
    state.players[1].tags = ("out", "said_last")
    assert [p["tags"] for p in payload_for(state)["players"]] == [[], ["out", "said_last"], []]


def _entries(values: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "label": k.title(), "value": v} for k, v in values.items()]


def _zone(zone_id: str, label: str, layout: str, count: int, top: Any = None) -> dict[str, Any]:
    return {
        "zone_id": zone_id, "label": label, "layout": layout, "count": count,
        "top_card": top, "cards": [],
    }


def test_public_state_is_sent_as_plain_json() -> None:
    fields = {"colour": "red", "n": 3, "f": 1.5, "on": False, "none": None}
    payload = payload_for(make_state(public_state=public(4, -1, _entries(fields))))
    assert payload["public_state"] == {
        "draw_pile_count": 4, "turn_direction": -1, "fields": _entries(fields),
    }
    json.dumps(payload)


@pytest.mark.parametrize("count", [None, 0, 7])
def test_draw_pile_zone_only_when_count_is_not_null(count: int | None) -> None:
    card = Card("t1", {"a": "1"})
    payload = payload_for(make_state(table=Table((card,)), public_state=public(count)))
    top = payload["table"]["top_card"]
    expected = [_zone("table_pile", "Table Pile", "stack", 1, top)]
    if count is not None:
        expected.insert(0, _zone("draw_pile", "Draw Pile", "facedown", count))
    assert payload["zones"] == expected


def test_empty_table_has_null_top_card() -> None:
    assert payload_for(make_state())["zones"] == [_zone("table_pile", "Table Pile", "stack", 0)]


def test_only_the_active_player_gets_available_actions() -> None:
    state = make_state(available_actions=(_action(),))
    assert payload_for(state)["you"]["available_actions"] == [
        {
            "action_type": "play",
            "kind": "card_selection",
            "style": "primary",
            "label": "Play",
            "playable_card_ids": ["HIDID11Z"],
            "choice_id": None,
            "options": [],
            "min_cards": 1,
            "max_cards": 2,
            "params_schema": PARAMS,
        }
    ]
    for viewer in ("player-2", "player-3"):
        assert payload_for(state, viewer)["you"]["available_actions"] == []


@pytest.mark.parametrize("kind,low,high,sent", [
    ("simple", 0, 0, (None, None)),
    ("card_selection", 0, 2, (0, 2)),
])
def test_card_counts_are_null_only_for_simple_actions(
    kind: str, low: int, high: int, sent: tuple[int | None, int | None]
) -> None:
    action = _action(
        kind=kind, playable_card_ids=(), min_cards=low, max_cards=high, params_schema={}
    )
    wire = payload_for(make_state(available_actions=(action,)))["you"]["available_actions"][0]
    assert (wire["min_cards"], wire["max_cards"]) == sent
    assert wire["params_schema"] is None


def test_open_choice_leaves_no_actions_and_names_the_chooser() -> None:
    answer = _action(action_type="choose", label="Choose", playable_card_ids=(), min_cards=0,
                     max_cards=0, params_schema={})
    state = make_state(available_actions=(answer,), pending_choice=_choice("player-2"))
    chooser = payload_for(state, "player-2")
    other = payload_for(state, "player-1")
    assert chooser["you"]["available_actions"] == []
    assert other["you"]["available_actions"] == []
    assert chooser["pending_choice"]["player_id"] == "player-2"
    assert other["pending_choice"]["player_id"] == "player-2"
    assert chooser["pending_choice"]["options"] == [
        {"value": "HIDVALUEZ", "label": "HIDLABELZ", "accent_hex": "#aabbcc"},
        {"value": "b", "label": "B", "accent_hex": None},
    ]
    assert other["pending_choice"]["options"] == []


def test_finished_state_has_no_available_actions() -> None:
    state = make_state(phase=GamePhase.FINISHED, available_actions=(_action(),))
    payload = payload_for(state)
    assert payload["phase"] == "FINISHED"
    assert payload["you"]["available_actions"] == []


def test_pending_choice_options_only_for_the_chooser() -> None:
    state = make_state(pending_choice=_choice("player-2"))
    shared = {"choice_id": "pick", "player_id": "player-2", "prompt": "Pick one"}
    assert payload_for(state, "player-2")["pending_choice"] == {
        **shared,
        "options": [
            {"value": "HIDVALUEZ", "label": "HIDLABELZ", "accent_hex": "#aabbcc"},
            {"value": "b", "label": "B", "accent_hex": None},
        ],
    }
    for viewer in ("player-1", "player-3"):
        assert payload_for(state, viewer)["pending_choice"] == {**shared, "options": []}


def test_no_choice_and_no_last_action_are_null() -> None:
    payload = payload_for(make_state())
    assert payload["pending_choice"] is None
    assert payload["last_action"] is None


def test_last_action_carries_summary_details_and_nested_cards() -> None:
    last = payload_for(make_state(last_action=_last_action()))["last_action"]
    assert set(last) == {"player_id", "username", "action_type", "cards", "summary", "details"}
    assert last["summary"] == "Alice: Play"
    assert last["details"] == {"k": [1, {"deep": [True, None]}]}
    assert set(last["cards"][0]) == {"card_id", "attributes", "display"}


def test_nested_frozen_values_reach_the_client_unchanged() -> None:
    state = make_state(
        available_actions=(_action(),),
        last_action=_last_action(),
        public_state=public(2, 1, _entries({"colour": "red"})),
    )
    with session(ScriptedEngine(state)) as players:
        first = start(players)[0]
    assert first["you"]["available_actions"][0]["params_schema"] == PARAMS
    assert first["last_action"]["details"] == {"k": [1, {"deep": [True, None]}]}
    assert first["public_state"]["fields"] == _entries({"colour": "red"})


def _display(attributes: dict, card_display: dict | None) -> dict[str, Any]:
    return serializer.serialize_card(Card("id-1", attributes), card_display)["display"]


def _expected(corner: str, center: str, short: str, label: str, accent: str = "#1e1915",
              pills: list[str] | None = None) -> dict[str, Any]:
    return {
        "corner_label": corner, "center_symbol": center, "short_label": short, "label": label,
        "accent_hex": accent, "badge_pills": pills or [],
    }


ATTRS = {"a": "7", "b": "h"}
MAPPED = {
    "corner_template": "{a}{b}",
    "center_template": "{a}{b}",
    "short_template": "{a}{b}",
    "label_template": "{a} of {b}",
    "display_maps": {"a": {"7": "Seven"}, "b": {"h": "Hearts"}},
    "symbol_maps": {"a": {"7": "s7"}, "b": {"h": "sH"}},
    "center_maps": {"b": {"h": "cH"}},
}
DISPLAY_CASES = {
    "no card_display": (ATTRS, None, _expected("7", "", "7 h", "7 h")),
    "center ignores symbol maps": (
        ATTRS,
        {"center_template": "{a}", "symbol_maps": {"a": {"7": "s7"}}},
        _expected("7", "7", "7 h", "7 h"),
    ),
    "blank card": ({}, None, _expected("id-1", "", "id-1", "id-1")),
    "empty card_display": (ATTRS, {}, _expected("7", "", "7 h", "7 h")),
    "maps and precedence": (ATTRS, MAPPED, _expected("SevenHearts", "SevencH", "s7sH", "7 of h")),
    "label without template is the raw values": (
        ATTRS, {"short_template": "<{a}>"}, _expected("7", "", "<7>", "7 h")
    ),
    "missing attribute and strip": (
        ATTRS,
        {"corner_template": " {zz} {a} ", "center_template": "{zz}"},
        _expected("7", "", "7 h", "7 h"),
    ),
    "empty results fall back": (
        ATTRS,
        {"corner_template": "{zz}", "short_template": "{zz}", "label_template": "{zz}"},
        _expected("7", "", "7 h", "7 h"),
    ),
    "accent by value": (
        ATTRS,
        {"accent_attr": "b", "accent_colors": {"h": "#ff0000", "default": "#00ff00"}},
        _expected("7", "", "7 h", "7 h", "#ff0000"),
    ),
    "accent default for unlisted value": (
        ATTRS,
        {"accent_attr": "b", "accent_colors": {"x": "#ff0000", "default": "#00ff00"}},
        _expected("7", "", "7 h", "7 h", "#00ff00"),
    ),
    "accent default alone": (
        ATTRS, {"accent_colors": {"default": "#00ff00"}},
        _expected("7", "", "7 h", "7 h", "#00ff00"),
    ),
    "accent without default": (
        ATTRS, {"accent_attr": "b", "accent_colors": {"x": "#ff0000"}},
        _expected("7", "", "7 h", "7 h"),
    ),
    "badges in map key order": (
        ATTRS,
        {"badge_map": {"b": {"h": ["B1", "B2"]}, "a": {"7": "A"}, "zz": {"q": "no"}}},
        _expected("7", "", "7 h", "7 h", pills=["B1", "B2", "A"]),
    ),
}


@pytest.mark.parametrize("attrs,config,expected", DISPLAY_CASES.values(), ids=DISPLAY_CASES.keys())
def test_card_display_values(attrs: dict, config: dict | None, expected: dict) -> None:
    assert _display(attrs, config) == expected


@pytest.mark.parametrize(
    "template,value,expected",
    [
        ("{a.__class__}", "7", "{a.__class__}"),
        ("{a[0]}", "7", "{a[0]}"),
        ("{a!r}{a:>9}", "7", "{a!r}{a:>9}"),
        ("{a}", "{b}", "{b}"),
        ("{a}", "{a.__class__}", "{a.__class__}"),
    ],
)
def test_templates_never_traverse_or_expand_twice(template: str, value: str, expected: str) -> None:
    display = _display(
        {"a": value, "b": "SHOULD-NOT-APPEAR"},
        {"corner_template": template, "short_template": template},
    )
    assert display["corner_label"] == expected
    assert display["short_label"] == expected


def test_state_card_display_applies_to_hand_table_and_last_action() -> None:
    card_display = frozen({"short_template": "S-{a}", "badge_map": {"a": {"1": ["P"]}}})
    card = Card("t1", {"a": "1"})
    state = make_state(
        card_display=card_display,
        table=Table((card,)),
        last_action=_last_action(cards=(card,)),
    )
    state.players[0].hand.cards = (card,)
    payload = payload_for(state)
    for shown in (
        payload["you"]["hand"][0],
        payload["table"]["top_card"],
        payload["table"]["cards"][0],
        payload["zones"][0]["top_card"],
        payload["last_action"]["cards"][0],
    ):
        assert shown["display"]["short_label"] == "S-1"
        assert shown["display"]["badge_pills"] == ["P"]


def test_serializer_does_not_import_the_interpreter() -> None:
    tree = ast.parse(Path(serializer.__file__).read_text(encoding="utf-8"))
    names = [
        name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in [getattr(node, "module", None) or "", *(a.name for a in node.names)]
    ]
    assert not [n for n in names if "interpreter" in n]

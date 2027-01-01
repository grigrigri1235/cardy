"""Unit tests for player-specific GameState and EngineResult serializer (Issue #22)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

import pytest

from cardy.contracts.engine import (
    AvailableAction,
    ChoiceOption,
    EngineResult,
    GameAction,
    GamePhase,
    LastAction,
    PendingChoice,
)
from cardy.contracts.errors import PlayerNotFoundError
from cardy.networking.serializer import (
    serialize_card,
    serialize_game_over,
    serialize_last_action,
    serialize_state_for_player,
    serialize_state_per_player,
)
from tests.doubles.fake_engine import (
    FakeCard,
    FakeGameEngine,
    FakeGameState,
    FakeHand,
    FakePlayer,
    FakeTable,
    wire_card,
)


def _metadata_card(card_id: str, suit: str, rank: str) -> FakeCard:
    return FakeCard(card_id, {"suit": suit, "rank": rank})


_CARD_DISPLAY = MappingProxyType(
    {
        "corner_template": "{kind}",
        "center_template": "{kind}{tone}",
        "short_template": "{kind} {tone}",
        "label_template": "{tone} {kind}",
        "display_maps": {"kind": {"k1": "One"}, "tone": {"t1": "Dark"}},
        "center_maps": {"kind": {"k1": "C"}},
        "symbol_maps": {"kind": {"k1": "S"}, "tone": {"t1": "*"}},
        "accent_attr": "tone",
        "accent_colors": {"t1": "#112233", "default": "#445566"},
        "badge_map": {"tone": {"t1": ("low", "cold")}, "kind": {"k1": "first"}},
    }
)


def test_serialize_card_without_card_display() -> None:
    assert serialize_card(FakeCard("c-1")) == wire_card("c-1")
    assert serialize_card(FakeCard("c-2", {"a": "x", "b": "y"})) == wire_card(
        "c-2", a="x", b="y"
    )


def test_serialize_card_applies_card_display_maps() -> None:
    card = FakeCard("c-1", {"kind": "k1", "tone": "t1"})
    assert serialize_card(card, _CARD_DISPLAY)["display"] == {
        "corner_label": "One",
        "center_symbol": "CDark",
        "short_label": "S *",
        "label": "t1 k1",
        "accent_hex": "#112233",
        "badge_pills": ["low", "cold", "first"],
    }


def test_card_display_handles_missing_attributes_and_falls_back() -> None:
    display = serialize_card(FakeCard("c-1", {"other": "z"}), _CARD_DISPLAY)["display"]
    assert display == {
        "corner_label": "z",
        "center_symbol": "",
        "short_label": "z",
        "label": "z",
        "accent_hex": "#445566",
        "badge_pills": [],
    }
    only_short = {"short_template": " {a} ", "accent_colors": {"default": "#000000"}}
    display = serialize_card(FakeCard("c-2", {"a": "x"}), only_short)["display"]
    assert (display["short_label"], display["label"]) == ("x", "x")
    assert display["accent_hex"] == "#000000"


def test_template_text_is_never_expanded_twice_or_traversed() -> None:
    card = FakeCard("c-1", {"a": "{b}", "b": "secret"})
    display = serialize_card(
        card, {"label_template": "{a} {a.__class__} {a[0]} {0}"}
    )["display"]
    assert display["label"] == "{b} {a.__class__} {a[0]} {0}"


def _choice_state(**overrides: Any) -> FakeGameState:
    players = (
        FakePlayer("p1", "Alice", FakeHand((FakeCard("a-1"),)), ("out",)),
        FakePlayer("p2", "Bob", FakeHand((FakeCard("b-1"),))),
    )
    values: dict[str, Any] = {
        "phase": GamePhase.PLAYING,
        "players": players,
        "table": FakeTable(()),
        "active_player_id": "p1",
        "winner_id": None,
        "available_actions": (
            AvailableAction(
                "choose_it",
                "Pass (Empty Draw Pile)",
                ("a-1",),
                0,
                1,
                {"n": {"type": "option", "options": [{"value": "v", "label": "V"}]}},
                kind="card_selection",
                style="primary",
            ),
            AvailableAction("skip", "Skip", kind="simple", style="secondary"),
        ),
        "game_name": "some_game",
    }
    values.update(overrides)
    return FakeGameState(**values)


def test_state_update_has_exactly_the_documented_keys() -> None:
    payload = serialize_state_for_player(_choice_state(), "p1")
    assert set(payload) == {
        "phase", "game_name", "active_player_id", "winner_id", "you", "players",
        "table", "zones", "public_state", "pending_choice", "last_action",
    }
    assert set(payload["you"]) == {"player_id", "username", "hand", "available_actions"}
    assert set(payload["players"][0]) == {
        "player_id", "username", "card_count", "is_active", "tags",
    }
    assert payload["game_name"] == "some_game"
    assert [p["tags"] for p in payload["players"]] == [["out"], []]
    assert payload["public_state"] == {
        "draw_pile_count": None, "turn_direction": 1, "fields": [],
    }
    assert payload["pending_choice"] is None


def test_available_actions_are_sent_to_the_holder_only() -> None:
    state = _choice_state()
    assert serialize_state_for_player(state, "p1")["you"]["available_actions"] == [
        {
            "action_type": "choose_it",
            "kind": "card_selection",
            "style": "primary",
            "choice_id": None,
            "options": [],
            "label": "Pass (Empty Draw Pile)",
            "playable_card_ids": ["a-1"],
            "min_cards": 0,
            "max_cards": 1,
            "params_schema": {
                "n": {"type": "option", "options": [{"value": "v", "label": "V"}]}
            },
        },
        {
            "action_type": "skip",
            "kind": "simple",
            "style": "secondary",
            "label": "Skip",
            "playable_card_ids": [],
            "min_cards": None,
            "max_cards": None,
            "params_schema": None,
            "choice_id": None,
            "options": [],
        },
    ]
    assert serialize_state_for_player(state, "p2")["you"]["available_actions"] == []
    finished = _choice_state(phase=GamePhase.FINISHED)
    assert serialize_state_for_player(finished, "p1")["you"]["available_actions"] == []


def test_pending_choice_options_are_hidden_from_observers() -> None:
    choice = PendingChoice("c", "p2", "Pick", (ChoiceOption("v", "Value"),))
    state = _choice_state(pending_choice=choice)
    chooser = serialize_state_for_player(state, "p2")
    observer = serialize_state_for_player(state, "p1")
    assert chooser["pending_choice"] == {
        "choice_id": "c",
        "player_id": "p2",
        "prompt": "Pick",
        "options": [{"value": "v", "label": "Value", "accent_hex": None}],
    }
    assert observer["pending_choice"] == {**chooser["pending_choice"], "options": []}
    # The chooser is the holder, so the active player gets no actions.
    assert observer["you"]["available_actions"] == []
    assert chooser["you"]["available_actions"] != []


def test_draw_pile_zone_appears_only_with_a_count() -> None:
    table = FakeTable((FakeCard("t-1"),))
    without = serialize_state_for_player(_choice_state(table=table), "p1")
    table_zone = {
        "zone_id": "table_pile",
        "label": "Table Pile",
        "layout": "stack",
        "count": 1,
        "top_card": wire_card("t-1"),
        "cards": [],
    }
    assert without["zones"] == [table_zone]
    public_state = MappingProxyType(
        {
            "draw_pile_count": 0,
            "turn_direction": -1,
            "fields": (MappingProxyType({"key": "who", "label": "Who", "value": None}),),
        }
    )
    payload = serialize_state_for_player(_choice_state(public_state=public_state), "p1")
    assert payload["zones"] == [
        {
            "zone_id": "draw_pile",
            "label": "Draw Pile",
            "layout": "facedown",
            "count": 0,
            "top_card": None,
            "cards": [],
        },
        {**table_zone, "count": 0, "top_card": None},
    ]
    assert payload["public_state"] == {
        "draw_pile_count": 0,
        "turn_direction": -1,
        "fields": [{"key": "who", "label": "Who", "value": None}],
    }


def test_nested_details_serialize_with_equal_content() -> None:
    details = {"a": [{"b": [1, None]}]}
    last = LastAction("p1", "Alice", "x", summary="did x", details=details)
    payload = serialize_state_for_player(_choice_state(last_action=last), "p2")
    assert json.loads(json.dumps(payload))["last_action"]["details"] == details
    assert payload["last_action"]["summary"] == "did x"


def test_serialize_state_for_player_isolates_hands_and_counts_on_empty_table() -> None:
    engine = FakeGameEngine(
        hands={
            "p1": ["alice-secret-1", "alice-secret-2", "alice-secret-3"],
            "p2": ["bob-secret-1", "bob-secret-2"],
        }
    )
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    p1_payload = serialize_state_for_player(state, "p1")
    p2_payload = serialize_state_for_player(state, "p2")

    assert p1_payload["phase"] == "PLAYING"
    assert p1_payload["active_player_id"] == "p1"
    assert p1_payload["winner_id"] is None
    assert p1_payload["you"] == {
        "player_id": "p1",
        "username": "Alice",
        "hand": [
            wire_card("alice-secret-1"),
            wire_card("alice-secret-2"),
            wire_card("alice-secret-3"),
        ], "available_actions": [
                    {"action_type": "play", "kind": "card_selection", "style": "primary", "label": "Play Card", "playable_card_ids": ["alice-secret-1", "alice-secret-2", "alice-secret-3"], "min_cards": 1, "max_cards": 3, "params_schema": None, "choice_id": None, "options": []},
                    {"action_type": "pass", "kind": "simple", "style": "secondary", "label": "Pass", "playable_card_ids": [], "min_cards": None, "max_cards": None, "params_schema": None, "choice_id": None, "options": []},
                ],
    }
    assert p1_payload["players"] == [
        {
            "player_id": "p1",
            "username": "Alice",
            "card_count": 3,
            "is_active": True, "tags": []
        },
        {
            "player_id": "p2",
            "username": "Bob",
            "card_count": 2,
            "is_active": False, "tags": []
        },
    ]
    assert p1_payload["table"] == {"cards": [], "top_card": None, "count": 0}

    p1_json = json.dumps(p1_payload)
    assert json.loads(p1_json) == p1_payload
    for secret in ("bob-secret-1", "bob-secret-2"):
        assert secret not in p1_json
    for player_entry in p1_payload["players"]:
        assert "hand" not in player_entry

    assert p2_payload["you"] == {
        "player_id": "p2",
        "username": "Bob",
        "hand": [
            wire_card("bob-secret-1"),
            wire_card("bob-secret-2"),
        ], "available_actions": [],
    }
    assert p2_payload["players"] == [
        {
            "player_id": "p1",
            "username": "Alice",
            "card_count": 3,
            "is_active": True, "tags": []
        },
        {
            "player_id": "p2",
            "username": "Bob",
            "card_count": 2,
            "is_active": False, "tags": []
        },
    ]
    p2_json = json.dumps(p2_payload)
    assert json.loads(p2_json) == p2_payload
    for secret in ("alice-secret-1", "alice-secret-2", "alice-secret-3"):
        assert secret not in p2_json
    for player_entry in p2_payload["players"]:
        assert "hand" not in player_entry


def test_serialize_state_after_plays_updates_table_counts_and_active_player() -> None:
    engine = FakeGameEngine(
        hands={
            "p1": ["a1", "a2"],
            "p2": ["b1", "b2"],
            "p3": ["c1", "c2"],
        }
    )
    engine.start_game([("p1", "Alice"), ("p2", "Bob"), ("p3", "Carol")])
    engine.handle_action(GameAction("p1", "play", {"card_ids": ["a1"]}))
    res = engine.handle_action(GameAction("p2", "play", {"card_ids": ["b2"]}))

    payload_for_p3 = serialize_state_for_player(res.state, "p3")

    assert payload_for_p3["active_player_id"] == "p3"
    assert payload_for_p3["winner_id"] is None
    assert payload_for_p3["table"] == {
        "cards": [wire_card("a1"), wire_card("b2")],
        "top_card": wire_card("b2"),
        "count": 2,
    }
    assert payload_for_p3["players"] == [
        {"player_id": "p1", "username": "Alice", "card_count": 1, "is_active": False, "tags": []},
        {"player_id": "p2", "username": "Bob", "card_count": 1, "is_active": False, "tags": []},
        {"player_id": "p3", "username": "Carol", "card_count": 2, "is_active": True, "tags": []},
    ]
    assert payload_for_p3["you"]["hand"] == [wire_card("c1"), wire_card("c2")]
    assert json.loads(json.dumps(payload_for_p3)) == payload_for_p3


def test_serialize_state_for_player_finished_state_includes_winner_id() -> None:
    engine = FakeGameEngine(hands={"p1": ["last-card"], "p2": ["b1", "b2"]})
    engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    result = engine.handle_action(GameAction("p1", "play", {"card_ids": ["last-card"]}))

    p2_payload = serialize_state_for_player(result.state, "p2")
    assert p2_payload["phase"] == "FINISHED"
    assert p2_payload["active_player_id"] is None
    assert p2_payload["winner_id"] == "p1"
    assert p2_payload["you"]["hand"] == [wire_card("b1"), wire_card("b2")]
    assert p2_payload["table"] == {
        "cards": [wire_card("last-card")],
        "top_card": wire_card("last-card"),
        "count": 1,
    }


def test_serialize_state_for_unknown_player_raises_player_not_found() -> None:
    engine = FakeGameEngine(hands={"p1": ["a1"], "p2": ["b1"]})
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    with pytest.raises(PlayerNotFoundError, match="p999"):
        serialize_state_for_player(state, "p999")

    empty_state = FakeGameState(
        phase=GamePhase.LOBBY,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id=None,
    )
    with pytest.raises(PlayerNotFoundError):
        serialize_state_for_player(empty_state, "p1")


def test_serialize_state_per_player_returns_mapping_for_all_players() -> None:
    engine = FakeGameEngine(hands={"p1": ["a1"], "p2": ["b1", "b2"]})
    state = engine.start_game([("p1", "Alice"), ("p2", "Bob")])

    all_payloads = serialize_state_per_player(state)
    assert set(all_payloads.keys()) == {"p1", "p2"}
    assert all_payloads["p1"]["you"]["hand"] == [wire_card("a1")]
    assert all_payloads["p2"]["you"]["hand"] == [wire_card("b1"), wire_card("b2")]
    assert all_payloads["p1"]["players"] == all_payloads["p2"]["players"]
    assert all_payloads["p1"]["table"] == all_payloads["p2"]["table"]

    empty_state = FakeGameState(
        phase=GamePhase.LOBBY,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id=None,
    )
    assert serialize_state_per_player(empty_state) == {}


def test_serialize_game_over_resolves_winner_username_and_json_roundtrip() -> None:
    engine = FakeGameEngine(hands={"p1": ["winning-card"], "p2": ["b1", "b2"]})
    engine.start_game([("p1", "Alice"), ("p2", "Bob")])
    result = engine.handle_action(GameAction("p1", "play", {"card_ids": ["winning-card"]}))

    payload = serialize_game_over(result)
    assert payload == {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "p1",
        "winner_username": "Alice",
    }
    assert json.loads(json.dumps(payload)) == payload


def test_serialize_game_over_handles_none_winner_and_explicit_state_override() -> None:
    post_state = FakeGameState(
        phase=GamePhase.FINISHED,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id=None,
    )
    draw_result = EngineResult(
        state=post_state,
        game_over=True,
        winner_id=None,
        reason="insufficient_players",
    )
    assert serialize_game_over(draw_result) == {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": None,
        "winner_username": None,
    }

    prior_state = FakeGameState(
        phase=GamePhase.PLAYING,
        players=(
            FakePlayer(player_id="p2", username="Bob", hand=FakeHand([FakeCard("b1")])),
        ),
        table=FakeTable(),
        active_player_id="p2",
        winner_id=None,
    )
    forfeit_result = EngineResult(
        state=post_state,
        game_over=True,
        winner_id="p2",
        reason="opponent_disconnected",
    )
    assert serialize_game_over(forfeit_result, state=prior_state) == {
        "phase": "FINISHED",
        "reason": "opponent_disconnected",
        "winner_id": "p2",
        "winner_username": "Bob",
    }

    unknown_winner_result = EngineResult(
        state=post_state,
        game_over=True,
        winner_id="p-missing",
        reason="forfeit",
    )
    assert serialize_game_over(unknown_winner_result) == {
        "phase": "FINISHED",
        "reason": "forfeit",
        "winner_id": "p-missing",
        "winner_username": None,
    }


@dataclass(frozen=True)
class _ExtendedState(FakeGameState):
    """State carrying hidden data that must never reach a client."""

    deck: tuple[str, ...] = ("deck-secret-1", "deck-secret-2")
    shuffle_seed: int = 987654
    vars: Any = field(
        default_factory=lambda: MappingProxyType({"hidden_var": "var-secret"})
    )
    scratch: Any = field(
        default_factory=lambda: MappingProxyType({"secret_key": "secret-value"})
    )


def _extended_state(**overrides: Any) -> _ExtendedState:
    players = (
        FakePlayer("p1", "Alice", FakeHand((_metadata_card("a-1", "hearts", "A"),))),
        FakePlayer("p2", "Bob", FakeHand((FakeCard("b-1"), FakeCard("b-2")))),
    )
    fields: dict[str, Any] = {
        "phase": GamePhase.PLAYING,
        "players": players,
        "table": FakeTable(()),
        "active_player_id": "p1",
        "winner_id": None,
    }
    fields.update(overrides)
    return _ExtendedState(**fields)


def test_serialize_last_action_none_and_play_and_pass() -> None:
    assert serialize_last_action(None) is None
    played = LastAction(
        "p2", "Bob", "play", (_metadata_card("c-9", "spades", "K"),)
    )
    assert serialize_last_action(played) == {
        "player_id": "p2",
        "username": "Bob",
        "action_type": "play",
        "cards": [wire_card("c-9", suit="spades", rank="K")],
        "summary": "",
        "details": {},
    }
    assert serialize_last_action(LastAction("p1", "Alice", "pass"))["cards"] == []


def test_card_display_applies_to_hand_table_and_last_action() -> None:
    card = FakeCard("c-1", {"kind": "k1", "tone": "t1"})
    state = _extended_state(
        players=(FakePlayer("p1", "Alice", FakeHand((card,))),),
        table=FakeTable((card,)),
        last_action=LastAction("p1", "Alice", "x", (card,)),
        card_display=_CARD_DISPLAY,
    )
    payload = serialize_state_for_player(state, "p1")
    for sent in (
        payload["you"]["hand"][0],
        payload["table"]["top_card"],
        payload["table"]["cards"][0],
        payload["zones"][0]["top_card"],
        payload["last_action"]["cards"][0],
    ):
        assert sent["display"]["label"] == "t1 k1"


def test_payload_never_leaks_hidden_state() -> None:
    state = _extended_state(
        last_action=LastAction("p2", "Bob", "pass"),
    )
    payload = serialize_state_for_player(state, "p1")
    assert "custom" + "_state" not in payload
    assert "vars" not in payload
    text = json.dumps(payload)
    for forbidden in (
        '"deck"',
        "deck-secret",
        "hidden_var",
        "var-secret",
        "has_" + "passed",
        "shuffle_seed",
        "custom" + "_state",
        "secret_key",
        "secret-value",
        "987654",
        "b-1",
        "b-2",
    ):
        assert forbidden not in text

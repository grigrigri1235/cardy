"""#137: the design document's state message, from the real engine (Taki and President)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.engine.adapter import make_engine
from cardy.networking.serializer import serialize_card, serialize_state_for_player
from tests.doubles.fake_engine import FakeCard
from tests.integration.test_genericity_gate import CONFIGS, check_schema, pick_move

ATTRIBUTES = {"taki": {"color", "value"}, "president": {"suit", "rank"}}
FIELD = {"taki": ("active_color", "Active Color"), "president": ("round_holder", "Round Holder")}


def _snapshots(game: str, players: int, seed: int) -> Iterator[tuple[Any, dict[str, Any]]]:
    data = GameConfig.from_json_file(CONFIGS / f"{game}.json").to_dict()
    data["shuffle_seed"] = seed
    engine = make_engine(GameConfig.from_dict(data))
    ids = [f"player-{i}" for i in range(1, players + 1)]
    engine.start_game([(pid, pid.title()) for pid in ids])
    for _ in range(2000):
        state = engine.get_state()
        payloads = {pid: serialize_state_for_player(state, pid) for pid in ids}
        yield state, payloads
        if state.phase is GamePhase.FINISHED:
            return
        holder = state.active_player_id
        action_type, move = pick_move(payloads[holder])
        engine.handle_action(GameAction(holder, action_type, move))


def _cards(payload: dict[str, Any]) -> list[dict[str, Any]]:
    last = payload["last_action"]
    top = [payload["table"]["top_card"], *(z["top_card"] for z in payload["zones"])]
    return [
        *payload["you"]["hand"],
        *payload["table"]["cards"],
        *(card for card in top if card is not None),
        *(last["cards"] if last else []),
    ]


def _check_secrecy(state: Any, viewer: str, payload: dict[str, Any]) -> None:
    hidden = list(state.deck.cards)
    for player in state.players:
        if player.player_id != viewer:
            hidden += player.hand.cards
    text = json.dumps(payload)
    leaked = [c.card_id for c in hidden if f'"{c.card_id}"' in text]
    assert not leaked, f"{viewer} was sent hidden cards: {leaked}"
    for secret in ('"vars"', '"deck"', "shuffle_seed"):
        assert secret not in text
    if viewer != state.active_player_id:
        assert payload["you"]["available_actions"] == []
    choice = payload["pending_choice"]
    if choice is not None and viewer != choice["player_id"]:
        assert choice["options"] == []


@pytest.mark.parametrize("game,players", [("taki", 2), ("president", 3)])
def test_every_message_has_exactly_the_design_shape_and_no_secrets(
    game: str, players: int
) -> None:
    choices = 0
    for seed in range(1, 6):
        for state, payloads in _snapshots(game, players, seed):
            for viewer, payload in payloads.items():
                check_schema(payload)
                assert payload["game_name"] == game
                for card in _cards(payload):
                    assert set(card["attributes"]) == ATTRIBUTES[game], card
                fields = payload["public_state"]["fields"]
                assert [(f["key"], f["label"]) for f in fields] == [FIELD[game]]
                assert (payload["public_state"]["draw_pile_count"] is None) == (
                    game == "president"
                )
                _check_secrecy(state, viewer, payload)
            choices += state.pending_choice is not None
    if game == "taki":
        assert choices, "no color choice came up in five games"


PRESIDENT_DISPLAY = {
    "corner_template": "{rank}", "center_template": "{suit}",
    "short_template": "{rank}{suit}",
    "display_maps": {"suit": {"spades": "♠", "clubs": "♣", "hearts": "♥", "diamonds": "♦"}},
    "symbol_maps": {"suit": {"spades": "S", "clubs": "C", "hearts": "H", "diamonds": "D"}},
    "accent_attr": "suit",
    "accent_colors": {"spades": "#1e1915", "clubs": "#1e1915",
                      "hearts": "#99221e", "diamonds": "#99221e"},
    "badge_map": {"rank": {"2": "CLEAR"}},
}
TAKI_DISPLAY = {
    "corner_template": "{value}", "center_template": "{value}",
    "short_template": "{color}:{value}",
    "display_maps": {"value": {"stop": "STOP", "reverse": "REV", "plus": "+",
                               "change_color": "WILD"}},
    "center_maps": {"value": {"stop": "⊘", "reverse": "⇄", "plus": "+", "change_color": "★"}},
    "accent_attr": "color",
    "accent_colors": {"red": "#99221e", "blue": "#234f7a", "green": "#28613b",
                      "yellow": "#9e7418", "wild": "#5c3b6e"},
    "badge_map": {"value": {"stop": "SKIP", "reverse": "DIR", "plus": "+TURN",
                            "change_color": "COLOR"}},
}


@pytest.mark.parametrize("attributes,card_display,expected", [
    (
        {"suit": "hearts", "rank": "2"}, PRESIDENT_DISPLAY,
        {"corner_label": "2", "center_symbol": "♥", "short_label": "2H",
         "accent_hex": "#99221e", "badge_pills": ["CLEAR"]},
    ),
    (
        {"color": "red", "value": "stop"}, TAKI_DISPLAY,
        {"corner_label": "STOP", "center_symbol": "⊘", "short_label": "red:stop",
         "label": "red stop", "accent_hex": "#99221e", "badge_pills": ["SKIP"]},
    ),
], ids=["2 of hearts", "red stop"])
def test_design_card_display_blocks(
    attributes: dict, card_display: dict, expected: dict
) -> None:
    display = serialize_card(FakeCard("card-001", attributes), card_display)["display"]
    assert {key: display[key] for key in expected} == expected

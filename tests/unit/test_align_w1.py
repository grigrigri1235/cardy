"""The STATE_UPDATE shape of the design document (W1).

The states are small stand-ins with the engine's attribute names, so this file
does not depend on the engine package.
"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from cardy.contracts.engine import GamePhase, LastAction
from cardy.networking.serializer import serialize_card, serialize_state_for_player

RED, BLACK = "#99221e", "#1e1915"
TAKI_DISPLAY = {
    "corner_template": "{value}",
    "center_template": "{value}",
    "short_template": "{color}:{value}",
    "label_template": "{color} {value}",
    "symbol_maps": {"color": {"red": "R", "blue": "B"}, "value": {"stop": "STOP"}},
    "display_maps": {"value": {"stop": "STOP"}},
    "center_maps": {"value": {"stop": "⊘"}},
    "accent_attr": "color",
    "accent_colors": {"red": RED, "blue": "#234f7a"},
    "badge_map": {"value": {"stop": "SKIP"}},
}
_SUITS = {"spades": "♠", "clubs": "♣", "hearts": "♥", "diamonds": "♦"}
PRESIDENT_DISPLAY = {
    "corner_template": "{rank}",
    "center_template": "{suit}",
    "short_template": "{rank}{suit}",
    "label_template": "{rank} of {suit}",
    "display_maps": {"suit": _SUITS},
    "symbol_maps": {"suit": {"spades": "S", "clubs": "C", "hearts": "H"}},
    "accent_attr": "suit",
    "accent_colors": {"spades": BLACK, "clubs": BLACK, "hearts": RED},
    "badge_map": {"rank": {"2": "CLEAR"}},
}

TAKI_MESSAGE = r"""
{"phase":"PLAYING","game_name":"taki","active_player_id":"player-1","winner_id":null,
"you":{"player_id":"player-1","username":"Alice","hand":[
{"card_id":"card-012","attributes":{"color":"red","value":"stop"},"display":{"corner_label":"STOP","center_symbol":"⊘","badge_pills":["SKIP"],"short_label":"R:STOP","label":"red stop","accent_hex":"#99221e"}},
{"card_id":"card-031","attributes":{"color":"blue","value":"7"},"display":{"corner_label":"7","center_symbol":"7","badge_pills":[],"short_label":"B:7","label":"blue 7","accent_hex":"#234f7a"}}],
"available_actions":[
{"action_type":"play","kind":"card_selection","label":"Play Card","style":"primary","min_cards":1,"max_cards":1,"playable_card_ids":["card-012"],"params_schema":null,"choice_id":null,"options":[]},
{"action_type":"draw","kind":"simple","label":"Draw Card","style":"secondary","min_cards":null,"max_cards":null,"playable_card_ids":[],"params_schema":null,"choice_id":null,"options":[]}]},
"players":[{"player_id":"player-1","username":"Alice","card_count":2,"is_active":true,"tags":[]},
{"player_id":"player-2","username":"Bob","card_count":4,"is_active":false,"tags":[]}],
"table":{"cards":[{"card_id":"card-005","attributes":{"color":"red","value":"5"},"display":{"corner_label":"5","center_symbol":"5","badge_pills":[],"short_label":"R:5","label":"red 5","accent_hex":"#99221e"}}],"top_card":{"card_id":"card-005","attributes":{"color":"red","value":"5"},"display":{"corner_label":"5","center_symbol":"5","badge_pills":[],"short_label":"R:5","label":"red 5","accent_hex":"#99221e"}},"count":1},
"zones":[{"zone_id":"draw_pile","label":"Draw Pile","layout":"facedown","count":85,"top_card":null,"cards":[]},
{"zone_id":"table_pile","label":"Table Pile","layout":"stack","count":1,"top_card":{"card_id":"card-005","attributes":{"color":"red","value":"5"},"display":{"corner_label":"5","center_symbol":"5","badge_pills":[],"short_label":"R:5","label":"red 5","accent_hex":"#99221e"}},"cards":[]}],
"public_state":{"draw_pile_count":85,"turn_direction":1,"fields":[{"key":"active_color","label":"Active Color","value":"red"}]},
"pending_choice":null,
"last_action":{"player_id":"player-2","username":"Bob","action_type":"draw","summary":"drew a card","cards":[],"details":{}}}
"""
PRESIDENT_MESSAGE = r"""
{"phase":"PLAYING","game_name":"president","active_player_id":"player-1","winner_id":null,
"you":{"player_id":"player-1","username":"Alice","hand":[
{"card_id":"card-027","attributes":{"suit":"hearts","rank":"2"},"display":{"corner_label":"2","center_symbol":"♥","badge_pills":["CLEAR"],"short_label":"2H","label":"2 of hearts","accent_hex":"#99221e"}},
{"card_id":"card-042","attributes":{"suit":"spades","rank":"4"},"display":{"corner_label":"4","center_symbol":"♠","badge_pills":[],"short_label":"4S","label":"4 of spades","accent_hex":"#1e1915"}}],
"available_actions":[
{"action_type":"play","kind":"card_selection","label":"Play Card","style":"primary","min_cards":1,"max_cards":1,"playable_card_ids":["card-027"],"params_schema":null,"choice_id":null,"options":[]},
{"action_type":"pass","kind":"simple","label":"Pass","style":"secondary","min_cards":null,"max_cards":null,"playable_card_ids":[],"params_schema":null,"choice_id":null,"options":[]}]},
"players":[{"player_id":"player-1","username":"Alice","card_count":2,"is_active":true,"tags":[]},
{"player_id":"player-2","username":"Bob","card_count":5,"is_active":false,"tags":[]},
{"player_id":"player-3","username":"Noa","card_count":6,"is_active":false,"tags":["passed"]}],
"table":{"cards":[{"card_id":"card-008","attributes":{"suit":"clubs","rank":"9"},"display":{"corner_label":"9","center_symbol":"♣","badge_pills":[],"short_label":"9C","label":"9 of clubs","accent_hex":"#1e1915"}}],"top_card":{"card_id":"card-008","attributes":{"suit":"clubs","rank":"9"},"display":{"corner_label":"9","center_symbol":"♣","badge_pills":[],"short_label":"9C","label":"9 of clubs","accent_hex":"#1e1915"}},"count":1},
"zones":[{"zone_id":"table_pile","label":"Table Pile","layout":"stack","count":1,"top_card":{"card_id":"card-008","attributes":{"suit":"clubs","rank":"9"},"display":{"corner_label":"9","center_symbol":"♣","badge_pills":[],"short_label":"9C","label":"9 of clubs","accent_hex":"#1e1915"}},"cards":[]}],
"public_state":{"draw_pile_count":null,"turn_direction":1,"fields":[{"key":"round_holder","label":"Round Holder","value":"Bob"}]},
"pending_choice":null,
"last_action":{"player_id":"player-3","username":"Noa","action_type":"pass","summary":"passed","cards":[],"details":{}}}
"""


def _card(card_id, **attributes):
    return NS(card_id=card_id, attributes=attributes)


def _action(action_type, label, ids=()):
    takes = bool(ids)
    return NS(
        action_type=action_type,
        label=label,
        kind="card_selection" if takes else "simple",
        style="primary" if takes else "secondary",
        min_cards=int(takes),
        max_cards=int(takes),
        playable_card_ids=tuple(ids),
        params_schema={},
    )


def _player(player_id, username, cards, tags=()):
    hand = list(cards)

    class _Hand:
        cards = hand

        def __len__(self):
            return len(hand)

    return NS(player_id=player_id, username=username, hand=_Hand(), tags=tags)


def _hidden(count):
    return [_card(f"hidden-{n}", color="green", value="1") for n in range(count)]


def _state(game_name, display, players, table, actions, draw, field, last):
    return NS(
        phase=GamePhase.PLAYING,
        game_name=game_name,
        active_player_id="player-1",
        winner_id=None,
        players=players,
        table=NS(cards=table, top_card=table[-1]),
        public_state={
            "draw_pile_count": draw,
            "turn_direction": 1,
            "fields": (dict(zip(("key", "label", "value"), field)),),
        },
        available_actions=actions,
        pending_choice=None,
        last_action=last,
        card_display=display,
    )


def _taki():
    hand = [
        _card("card-012", color="red", value="stop"),
        _card("card-031", color="blue", value="7"),
    ]
    return _state(
        "taki",
        TAKI_DISPLAY,
        [_player("player-1", "Alice", hand), _player("player-2", "Bob", _hidden(4))],
        [_card("card-005", color="red", value="5")],
        (
            _action("play", "Play Card", ["card-012"]),
            _action("draw", "Draw Card"),
        ),
        85,
        ("active_color", "Active Color", "red"),
        LastAction("player-2", "Bob", "draw", summary="drew a card"),
    )


def _president():
    hand = [
        _card("card-027", suit="hearts", rank="2"),
        _card("card-042", suit="spades", rank="4"),
    ]
    return _state(
        "president",
        PRESIDENT_DISPLAY,
        [
            _player("player-1", "Alice", hand),
            _player("player-2", "Bob", _hidden(5)),
            _player("player-3", "Noa", _hidden(6), ("passed",)),
        ],
        [_card("card-008", suit="clubs", rank="9")],
        (_action("play", "Play Card", ["card-027"]), _action("pass", "Pass")),
        None,
        ("round_holder", "Round Holder", "Bob"),
        LastAction("player-3", "Noa", "pass", summary="passed"),
    )


@pytest.mark.parametrize(
    ("state", "expected"), [(_taki(), TAKI_MESSAGE), (_president(), PRESIDENT_MESSAGE)]
)
def test_state_message_matches_the_document_example(state, expected):
    assert serialize_state_for_player(state, "player-1") == json.loads(expected)


def test_others_and_choosers_get_no_actions():
    state = _taki()
    other = serialize_state_for_player(state, "player-2")
    assert other["you"]["available_actions"] == []
    state.pending_choice = NS(
        choice_id="c1", player_id="player-1", prompt="Pick", options=()
    )
    chooser = serialize_state_for_player(state, "player-1")
    assert chooser["you"]["available_actions"] == []


def test_card_selection_may_have_min_zero_and_params_schema_is_kept():
    state = _taki()
    action = _action("play", "Play Card", ["card-012"])
    action.min_cards = 0
    action.params_schema = {"n": {"type": "integer"}}
    state.available_actions = (action,)
    sent = serialize_state_for_player(state, "player-1")["you"]["available_actions"][0]
    assert (sent["min_cards"], sent["max_cards"]) == (0, 1)
    assert sent["params_schema"] == {"n": {"type": "integer"}}


@pytest.mark.parametrize(
    ("display", "attributes", "corner", "center", "short", "label"),
    [
        (PRESIDENT_DISPLAY, {"suit": "hearts", "rank": "2"},
         "2", "♥", "2H", "2 of hearts"),
        (TAKI_DISPLAY, {"color": "red", "value": "stop"},
         "STOP", "⊘", "R:STOP", "red stop"),
        # Without symbol_maps the short text is raw, not display_maps.
        ({**TAKI_DISPLAY, "symbol_maps": {}}, {"color": "red", "value": "stop"},
         "STOP", "⊘", "red:stop", "red stop"),
        # center_maps, then display_maps, then raw.
        ({"center_template": "{value}", "display_maps": {"value": {"stop": "S"}},
          "symbol_maps": {"value": {"stop": "x"}}}, {"value": "stop"},
         "stop", "S", "stop", "stop"),
        # No templates: raw values joined by a space.
        ({"symbol_maps": {"suit": {"hearts": "H"}}}, {"suit": "hearts", "rank": "2"},
         "hearts", "", "hearts 2", "hearts 2"),
    ],
)
def test_card_display_lookups(display, attributes, corner, center, short, label):
    shown = serialize_card(_card("c", **attributes), display)["display"]
    assert (
        shown["corner_label"],
        shown["center_symbol"],
        shown["short_label"],
        shown["label"],
    ) == (corner, center, short, label)

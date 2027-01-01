"""Deck forms and the shipped configs of the rule language alignment (#145)."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError

_CONFIGS = Path(__file__).resolve().parents[2] / "configs"

# The blocks of the design document (sprint3_replan.html), copied by script.
# The one comment in President's rules holds the on_player_removed list, and
# card_display also has 'label_template' (Taki also 'symbol_maps').

PRESIDENT_DECK = r"""{ "groups":[{ "cartesian":{ "suit":["clubs","diamonds","hearts","spades"],
    "rank":["2","3","4","5","6","7","8","9","10","J","Q","K","A"] }, "copies":1 }] }"""

PRESIDENT_RULES = r"""{
    "orderings":{ "ranks":["3","4","5","6","7","8","9","10","J","Q","K","A"] },
    "initial_vars":{ "holder_id":null }, "turn_order":{ "skip_tagged":"passed" },
    "actions": {
      "play":{ "kind":"card_selection", "style":"primary", "min_cards":1, "max_cards":1, "past_tense":"played",
        "validate":[{"when":"card.rank == '2' or in_ordering('ranks', card.rank)", "error_type":"invalid_card", "error_message":"Unknown rank."},
          {"when":"top_card == null or card.rank == '2' or order_index('ranks', card.rank) >= order_index('ranks', top_card.rank)", "error_type":"invalid_card", "error_message":"Must beat/match top card or play 2."}],
        "effects":[{"do":"move_cards","to":"table"},{"do":"set_var","name":"holder_id","value":"player.id"},
          {"if":"card.rank == '2'","then":[{"do":"clear_pile","pile":"table"},{"do":"clear_all_player_tags","tag":"passed"},{"do":"set_var","name":"holder_id","value":"null"},{"do":"repeat_turn"}]}] },
      "pass":{ "kind":"simple", "label":"Pass", "style":"secondary", "counts_as_turn":false, "past_tense":"passed",
        "validate":[{"when":"top_card != null","error_type":"invalid_action","error_message":"Cannot pass on empty table."}],
        "effects":[{"do":"add_player_tag","player":"player.id","tag":"passed"},
          {"if":"player_exists(vars.holder_id) and count(without(players_without_tag('passed'), vars.holder_id)) == 0",
           "then":[{"do":"set_turn","player":"vars.holder_id"},{"do":"clear_pile","pile":"table"},{"do":"clear_all_player_tags","tag":"passed"},{"do":"set_var","name":"holder_id","value":"null"}],
           "else":[{"if":"not player_exists(vars.holder_id) and count(players_without_tag('passed')) <= 1",
             "then":[{"do":"set_turn","player":"first(players_without_tag('passed')) ?? next_player_id(player.id)"},{"do":"clear_pile","pile":"table"},{"do":"clear_all_player_tags","tag":"passed"},{"do":"set_var","name":"holder_id","value":"null"}]}]}] }
    },
    "triggers":{ "on_player_removed":[
      {"if": "player_count >= 2", "then": [
        {"if": "vars.holder_id == removed_player_id", "then": [
          {"do": "set_var", "name": "holder_id", "value": "null"}]},
        {"if": "count(without(players_without_tag('passed'), vars.holder_id)) == 0 or (vars.holder_id == null and count(players_without_tag('passed')) <= 1)",
         "then": [
          {"do": "set_turn", "player": "vars.holder_id ?? first(players_without_tag('passed')) ?? next_player_id(removed_player_id)"},
          {"do": "clear_pile", "pile": "table"},
          {"do": "clear_all_player_tags", "tag": "passed"},
          {"do": "set_var", "name": "holder_id", "value": "null"}
         ],
         "else": [
          {"if": "has_tag(active_player_id, 'passed')", "then": [
            {"do": "set_turn", "player": "next_player_id(active_player_id, 'passed')"}]}
         ]}
      ]}
    ] },
    "public_state_view":[{ "key":"round_holder", "label":"Round Holder", "value":"player_name(vars.holder_id)" }]
  }"""

PRESIDENT_DISPLAY = r"""{ "corner_template":"{rank}", "center_template":"{suit}", "short_template":"{rank}{suit}", "label_template":"{rank} of {suit}",
  "display_maps":{"suit":{"spades":"♠","clubs":"♣","hearts":"♥","diamonds":"♦"}},
  "symbol_maps":{"suit":{"spades":"S","clubs":"C","hearts":"H","diamonds":"D"}},
  "accent_attr":"suit", "accent_colors":{"spades":"#1e1915","clubs":"#1e1915","hearts":"#99221e","diamonds":"#99221e"},
  "badge_map":{"rank":{"2":"CLEAR"}} }"""

TAKI_DECK = r"""{ "groups":[
    { "cartesian":{ "color":["red","blue","green","yellow"], "value":["1","3","4","5","6","7","8","9","stop","reverse","plus"] }, "copies":2 },
    { "cards":[{ "color":"wild", "value":"change_color" }], "copies":4 } ] }"""

TAKI_RULES = r"""{
    "initial_vars":{ "active_color":null },
    "setup":{ "effects":[{ "do":"deal_to_pile","to":"table","count":1,"where":"card.color != 'wild' and card.value not in ['stop','reverse','plus']","reshuffle_rejected":true }] },
    "actions": {
      "play":{ "kind":"card_selection", "style":"primary", "min_cards":1, "max_cards":1, "past_tense":"played",
        "validate":[{"when":"top_card == null or card.color == 'wild' or (vars.active_color != null and card.color == vars.active_color) or (vars.active_color == null and (top_card.color == 'wild' or card.color == top_card.color or card.value == top_card.value))", "error_type":"invalid_card", "error_message":"Must match active color, top card, or be wild."}],
        "effects":[{"do":"move_cards","to":"table"},{"do":"set_var","name":"active_color","value":"null"},
          {"do":"skip_turns","count":1,"if":"card.value == 'stop'"},
          {"if":"card.value == 'reverse'","then":[{"do":"reverse_direction"},{"do":"repeat_turn","if":"player_count == 2"}]},
          {"do":"repeat_turn","if":"card.value == 'plus'"},
          {"do":"request_choice","choice_id":"choose_color","if":"card.value == 'change_color'"}] },
      "draw":{ "kind":"simple", "label":"Draw Card", "style":"secondary", "past_tense":"drew a card",
        "validate":[{"when":"deck_count > 0 or table_count > 1","error_type":"invalid_action","error_message":"No cards left."}],
        "effects":[{"do":"draw_cards","player":"player.id","count":1,"auto_recycle":true,"keep_top":1}] },
      "pass":{ "kind":"simple", "label":"Pass (Empty Draw Pile)", "counts_as_turn":false, "past_tense":"passed",
        "validate":[{"when":"deck_count == 0 and table_count <= 1","error_type":"invalid_action","error_message":"Draw pile not empty."}], "effects":[] }
    },
    "choices":{ "choose_color":{ "prompt":"Choose the active color", "options":["red","blue","green","yellow"],
      "on_resolve":[{"do":"set_var","name":"active_color","value":"choice"}], "on_cancel":[{"do":"set_var","name":"active_color","value":"null"}] }},
    "public_state_view":[{ "key":"active_color", "label":"Active Color", "value":"vars.active_color ?? top_card.color" }]
  }"""

TAKI_DISPLAY = r"""{ "corner_template":"{value}", "center_template":"{value}", "short_template":"{color}:{value}", "label_template":"{color} {value}",
  "symbol_maps":{"color":{"red":"R","blue":"B","green":"G","yellow":"Y","wild":"W"},"value":{"stop":"STOP","reverse":"REV","plus":"+","change_color":"WILD"}},
  "display_maps":{"value":{"stop":"STOP","reverse":"REV","plus":"+","change_color":"WILD"}},
  "center_maps":{"value":{"stop":"⊘","reverse":"⇄","plus":"+","change_color":"★"}},
  "accent_attr":"color", "accent_colors":{"red":"#99221e","blue":"#234f7a","green":"#28613b","yellow":"#9e7418","wild":"#5c3b6e"},
  "badge_map":{"value":{"stop":"SKIP","reverse":"DIR","plus":"+TURN","change_color":"COLOR"}} }"""
_EXPECTED = {
    "president": (PRESIDENT_DECK, PRESIDENT_RULES, PRESIDENT_DISPLAY),
    "taki": (TAKI_DECK, TAKI_RULES, TAKI_DISPLAY),
}


@pytest.mark.parametrize("name", sorted(_EXPECTED))
def test_shipped_config_holds_the_document_blocks(name: str) -> None:
    data = json.loads((_CONFIGS / f"{name}.json").read_text(encoding="utf-8"))
    deck, rules, display = (json.loads(text) for text in _EXPECTED[name])
    assert data["deck"] == deck
    assert data["rules"] == rules
    assert data["card_display"] == display


def _cards(name: str) -> list[dict[str, str]]:
    config = GameConfig.from_json_file(_CONFIGS / f"{name}.json")
    assert config.deck is not None
    return [dict(card) for card in config.deck]


def test_president_deals_the_same_card_order_as_before() -> None:
    ranks = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
    suits = ["clubs", "diamonds", "hearts", "spades"]
    assert _cards("president") == [{"rank": r, "suit": s} for s in suits for r in ranks]


def test_taki_deals_the_same_card_order_as_before() -> None:
    colors = ["red", "blue", "green", "yellow"]
    values = ["1", "3", "4", "5", "6", "7", "8", "9", "stop", "reverse", "plus"]
    colored = [
        {"color": color, "value": value}
        for color, value in itertools.product(colors, values)
        for _ in range(2)
    ]
    assert _cards("taki") == colored + [{"color": "wild", "value": "change_color"}] * 4


def _config(groups: list[Any], deck_size: int) -> GameConfig:
    return GameConfig.from_dict(
        {
            "deck_size": deck_size,
            "initial_hand_size": 1,
            "min_players": 2,
            "max_players": 2,
            "deck": {"groups": groups},
        }
    )


def test_cartesian_varies_the_last_attribute_fastest_and_keeps_copies_together() -> None:
    config = _config([{"cartesian": {"a": ["x", "y"], "b": ["1", "2"]}, "copies": 2}], 8)
    assert config.deck is not None
    assert [card["a"] + card["b"] for card in config.deck] == [
        "x1", "x1", "x2", "x2", "y1", "y1", "y2", "y2",
    ]


def test_cards_keep_their_order_may_repeat_and_keep_copies_together() -> None:
    groups = [{"cards": [{"a": "x"}, {"b": "y"}, {"a": "x"}], "copies": 2}, {"cards": [{"a": "z"}]}]
    config = _config(groups, 7)
    assert config.deck is not None
    assert [dict(card) for card in config.deck] == [
        {"a": "x"}, {"a": "x"}, {"b": "y"}, {"b": "y"}, {"a": "x"}, {"a": "x"}, {"a": "z"},
    ]


@pytest.mark.parametrize(
    "group, message",
    [
        ({"for_each": {"a": ["x"]}}, r"deck\.groups\[0\] has unknown key\(s\): for_each"),
        ({"attributes": {"a": "x"}}, r"deck\.groups\[0\] has unknown key\(s\): attributes"),
        ({"copies": 2}, r"deck\.groups\[0\] needs exactly one of 'cartesian' or 'cards'"),
        (
            {"cartesian": {"a": ["x"]}, "cards": [{"a": "x"}]},
            r"deck\.groups\[0\] needs exactly one of 'cartesian' or 'cards'",
        ),
        ({"cartesian": {}}, r"deck\.groups\[0\]\.cartesian must be a non-empty object"),
        ({"cartesian": [{"a": "x"}]}, r"deck\.groups\[0\]\.cartesian must be a non-empty object"),
        ({"cartesian": {"a": []}}, r"deck\.groups\[0\]\.cartesian\.a must be a non-empty list"),
        ({"cartesian": {"a": "x"}}, r"deck\.groups\[0\]\.cartesian\.a must be a non-empty list"),
        ({"cartesian": {"a": ["x", "x"]}}, r"deck\.groups\[0\]\.cartesian\.a repeats a value"),
        ({"cartesian": {"a": [""]}}, r"deck\.groups\[0\]\.cartesian attribute 'a'"),
        ({"cartesian": {"card_id": ["x"]}}, r"deck\.groups\[0\]\.cartesian must not define"),
        ({"cards": []}, r"deck\.groups\[0\]\.cards must be a non-empty list"),
        ({"cards": {"a": "x"}}, r"deck\.groups\[0\]\.cards must be a non-empty list"),
        ({"cards": [{"a": "x"}, "y"]}, r"deck\.groups\[0\]\.cards\[1\] must be an object"),
        ({"cards": [{}]}, r"deck\.groups\[0\]\.cards\[0\] must not be empty"),
        ({"cards": [{"a": 1}]}, r"deck\.groups\[0\]\.cards\[0\] attribute 'a'"),
        ({"cards": [{"card_id": "x"}]}, r"deck\.groups\[0\]\.cards\[0\] must not define"),
        ({"cards": [{"a": "x"}], "copies": 0}, r"deck\.groups\[0\]\.copies must be"),
        ({"cards": [{"a": "x"}], "copies": True}, r"deck\.groups\[0\]\.copies must be"),
    ],
)
def test_deck_group_mistake_names_its_path(group: dict[str, Any], message: str) -> None:
    with pytest.raises(InvalidConfigError, match=message):
        _config([group], 2)


def test_deck_size_counts_cards_and_copies_before_expanding() -> None:
    groups = [{"cards": [{"a": "x"}, {"a": "y"}], "copies": 10**12}]
    with pytest.raises(InvalidConfigError, match="deck_size"):
        _config(groups, 2)

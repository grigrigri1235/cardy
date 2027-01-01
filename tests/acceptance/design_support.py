"""The President and Taki JSON blocks of the design document, ready to load.

``data/design_*.jsonc`` were copied by script from the document. The only text
that is not JSON is the comment in President's ``on_player_removed``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

DATA = Path(__file__).parent / "data"
_CONFIGS = Path(__file__).parents[2] / "configs"

_RESET = [
    {"do": "set_turn",
     "player": "vars.holder_id ?? first(players_without_tag('passed')) "
               "?? next_player_id(removed_player_id)"},
    {"do": "clear_pile", "pile": "table"},
    {"do": "clear_all_player_tags", "tag": "passed"},
    {"do": "set_var", "name": "holder_id", "value": "null"},
]

# What the comment stands for: forget a holder who left, reset the sub-round,
# skip a tagged active player.
REMOVAL_EFFECTS = [
    {"if": "player_count >= 2", "then": [
        {"if": "vars.holder_id == removed_player_id",
         "then": [{"do": "set_var", "name": "holder_id", "value": "null"}]},
        {"if": "count(without(players_without_tag('passed'), vars.holder_id)) == 0 "
               "or (vars.holder_id == null and count(players_without_tag('passed')) <= 1)",
         "then": _RESET,
         "else": [{"if": "has_tag(active_player_id, 'passed')",
                   "then": [{"do": "set_turn",
                             "player": "next_player_id(active_player_id, 'passed')"}]}]},
    ]}
]


def block_text(game: str) -> str:
    text = (DATA / f"design_{game}.jsonc").read_text(encoding="utf-8")
    effects = ",".join(json.dumps(effect) for effect in REMOVAL_EFFECTS)
    return re.sub(r"/\*.*?\*/", lambda _: effects, text, flags=re.S)


def block(game: str) -> dict:
    return json.loads(block_text(game))


def our_config(game: str) -> dict:
    return json.loads((_CONFIGS / f"{game}.json").read_text(encoding="utf-8"))

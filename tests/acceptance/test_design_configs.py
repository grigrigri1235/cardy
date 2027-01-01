"""Our game files carry the design document's deck and rules, and deal as before.

``data/deals_cb47b2e.json`` holds the cards dealt at commit cb47b2e for a few
seeds and player counts. The only change since: Taki's wild cards now have
``color: wild``.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from cardy.contracts.config import GameConfig
from cardy.engine.adapter import make_engine
from tests.acceptance.design_support import DATA, block, our_config

_ROOT = Path(__file__).parents[2]
_DEALS = json.loads((DATA / "deals_cb47b2e.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", ["deck", "rules"])
@pytest.mark.parametrize("game", ["president", "taki"])
def test_our_config_equals_the_document_block(game, key):
    assert our_config(game)[key] == block(game)[key], f"configs/{game}.json '{key}'"


@pytest.mark.parametrize("game", ["president", "taki"])
def test_our_config_keeps_the_attribute_order_of_the_document(game):
    # The order of the attributes decides the order of the unshuffled deck.
    def orders(data):
        return [list(group.get("cartesian", {})) for group in data["deck"]["groups"]]

    assert orders(our_config(game)) == orders(block(game))


@pytest.mark.parametrize("deal", sorted(_DEALS))
def test_same_seed_deals_the_same_cards(deal):
    game, players, seed = deal.split("-")
    config = GameConfig.from_json_file(_ROOT / "configs" / f"{game}.json")
    engine = make_engine(dataclasses.replace(config, shuffle_seed=int(seed)))
    state = engine.start_game([(f"p{i}", f"P{i}") for i in range(1, int(players) + 1)])

    def dump(cards):
        found = [dict(card.attributes) for card in cards]
        for attributes in found:
            if attributes.get("color") == "wild":
                del attributes["color"]
        return found

    assert {
        "hands": [dump(player.hand.cards) for player in state.players],
        "table": dump(state.table.cards),
        "deck": dump(state.deck.cards),
    } == _DEALS[deal]

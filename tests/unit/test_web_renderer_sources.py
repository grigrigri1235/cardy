"""Text checks for the web renderers against the new state message; no Node."""

import re
from pathlib import Path

RENDERERS = Path(__file__).resolve().parents[2] / "src/cardy/ui/web/static/renderers"


def source(name: str) -> str:
    return (RENDERERS / name).read_text(encoding="utf-8")


def test_zone_is_drawn_from_the_zone_alone():
    text = source("zones.js")
    assert "export function renderZone(zone) {" in text
    for name in ("zone_id", "zone.label", "top_card", "zone-count",
                 '"pile"', "pile-under", "pile-empty", "aria-hidden"):
        assert name in text
    assert "zone.cards" not in text


def test_actions_go_by_kind_and_carry_their_style():
    text = source("actions.js")
    assert 'action.kind !== "card_selection"' in text
    assert "dataset.style = action.style" in text
    assert not re.search(r"max_cards (===|>) 0", text)


def test_public_fields_show_their_label_and_skip_null():
    text = source("actions.js")
    assert "for (const { key, label, value } of publicState.fields)" in text
    assert "if (value === null) continue;" in text
    assert "item.dataset.field = key;" in text

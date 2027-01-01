"""Text checks for the card and zone renderers (#147); no Node is available."""

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[2] / "src" / "cardy" / "ui" / "web" / "static"


def source(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "export"),
    [("renderers/cards.js", "renderCard"), ("renderers/zones.js", "renderZone")],
)
def test_renderer_exports_its_function(name, export):
    assert re.search(rf"export function {export}\(", source(name))


@pytest.mark.parametrize("name", ["renderers/cards.js", "renderers/zones.js"])
def test_renderer_never_parses_html_or_reads_game_attributes(name):
    text = source(name)
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", text)
    assert not re.search(r"\b(rank|suit|colou?r)\b\s*(===|!==|\])|\.(rank|suit|color)\b", text)


def test_card_uses_the_named_classes_and_accent_property():
    text = source("renderers/cards.js")
    for name in ("card", "unplayable", "selected", "has-badge", "card-corner",
                 "card-corner-symbol", "card-center", "card-badge", "--card-accent"):
        assert name in text


def test_zones_cover_the_four_layouts_and_reduced_motion():
    text = source("renderers/zones.js")
    for name in ("stack", "facedown", "fan", "grid", "slap-down", "zone-count"):
        assert name in text
    css = source("styles.css")
    assert "@keyframes slapDown" in css
    assert "prefers-reduced-motion: reduce" in css


def test_unplayable_cards_keep_their_colour():
    rule = re.search(r"\.card\.unplayable \{(.*?)\}", source("styles.css"), re.S).group(1)
    assert "brightness" in rule
    assert "grayscale" not in rule


def test_game_over_says_who_won():
    text = source("app.js")
    for wording in ("`Winner: ${", "`Winners: ${", '"No winner"'):
        assert wording in text

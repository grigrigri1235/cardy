"""Text checks for the card and zone renderers (#147); no Node is available."""

from html.parser import HTMLParser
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


VOID = {"meta", "link", "br", "img", "input", "hr", "source"}


class Page(HTMLParser):
    """Every element with its attributes, its ancestors' ids and classes."""

    def __init__(self):
        super().__init__()
        self.open = []
        self.elements = []

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        self.elements.append((tag, attrs, [a for _, a in self.open]))
        if tag not in VOID:
            self.open.append((tag, attrs))

    def handle_endtag(self, tag):
        while self.open and self.open.pop()[0] != tag:
            pass


def page() -> Page:
    parsed = Page()
    parsed.feed(source("index.html"))
    return parsed


def find(parsed: Page, element_id: str):
    found = [e for e in parsed.elements if e[1].get("id") == element_id]
    assert len(found) == 1, f"index.html needs exactly one #{element_id}"
    return found[0]


@pytest.mark.parametrize(
    ("element_id", "parent"),
    [
        ("opponents", None), ("center", None), ("dock", None), ("hand", None),
        ("last-action", "center"), ("choice-banner", "center"), ("zones", "center"),
        ("public-state-bar", "center"), ("you-name", "dock"), ("you-tags", "dock"),
        ("turn-banner", "dock"), ("selection-hint", "dock"), ("actions-bar", "dock"),
        ("leave-text", "modal-leave"), ("leave-confirm", "modal-leave"),
        ("leave-cancel", "modal-leave"),
    ],
)
def test_table_markup_is_nested_as_named(element_id, parent):
    ancestors = find(page(), element_id)[2]
    if parent is None:
        assert "felt" in ancestors[-1].get("class", "").split(), "parent must be .felt"
        assert ancestors[-2].get("id") == "screen-table"
    else:
        assert parent in [a.get("id") for a in ancestors]


def test_table_parts_are_in_order_and_the_top_bar_is_complete():
    parsed = page()
    ids = [a["id"] for _, a, _ in parsed.elements if "id" in a]
    parts = ["opponents", "center", "dock", "hand"]
    assert [i for i in ids if i in parts] == parts
    for element_id in ("game-name", "connection-led", "table-leave", "wire-toggle"):
        classes = [a.get("class", "").split() for a in find(parsed, element_id)[2]]
        assert any("topbar" in c for c in classes), f"#{element_id} belongs in .topbar"
    find(parsed, "drawer-wire")
    assert find(parsed, "notice")[1].get("role") == "status"


def test_page_script_and_renderers_set_the_new_hooks():
    assert '"--n"' in source("app.js") and '"--i"' in source("app.js")
    assert re.search(r"data-style|dataset\.style", source("renderers/actions.js"))
    assert re.search(r"export function renderZone\(\s*zone\s*\)", source("renderers/zones.js"))


@pytest.mark.parametrize(
    "wording",
    [
        "Leave the game? The others play on.",
        "You host this game. Leaving ends it for everyone.",
        "The game ended: the host left or the connection was lost.",
    ],
)
def test_leaving_the_table_says_what_happens(wording):
    text = source("app.js") + source("index.html")
    assert wording in text
    assert "LEAVE" in source("app.js")


def test_game_over_says_who_won():
    text = source("app.js")
    for wording in ("`Winner: ${", "`Winners: ${", '"No winner"'):
        assert wording in text

"""The page's markup and page script."""

from html.parser import HTMLParser
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "src" / "cardy" / "ui" / "web" / "static"
VOID = {"meta", "link", "input", "br", "img"}


class Tree(HTMLParser):
    """Child ids (or tag names) of every element that has an id or a class."""

    def __init__(self):
        super().__init__()
        self.children: dict[str, list[str]] = {}
        self.stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name = attrs.get("id") or attrs.get("class") or tag
        if self.stack:
            self.children.setdefault(self.stack[-1], []).append(name)
        if tag not in VOID:
            self.stack.append(name)

    def handle_endtag(self, tag):
        if tag not in VOID:
            self.stack.pop()


def test_markup_follows_the_table():
    tree = Tree()
    tree.feed((STATIC / "index.html").read_text(encoding="utf-8"))
    kids = tree.children
    assert kids["topbar"] == [
        "h1", "game-name", "connection-led", "table-leave", "wire-toggle",
    ]
    assert kids["workspace"] == ["main", "drawer-wire"]
    assert kids["screen-table"] == ["felt"]
    assert kids["felt"] == ["opponents", "center", "dock", "hand"]
    assert kids["center"] == ["last-action", "choice-banner", "zones", "public-state-bar"]
    assert kids["dock"] == [
        "you-name", "you-tags", "turn-banner", "selection-hint", "actions-bar",
    ]
    assert {"modal-leave", "notice"} <= set(kids["body"])


def test_page_script_uses_the_new_message_and_server_fields():
    text = (STATIC / "app.js").read_text(encoding="utf-8")
    for name in (
        "config_path", "join_address", "is_host",
        "Array.isArray(raw.zones)", '"card_selection"', "--n", "--i", '"LEAVE"',
        " left the game", " cleared", "Select a card", "Waiting for ",
        "The game ended: the host left or the connection was lost.",
    ):
        assert name in text, name
    assert "data?.error" not in text


def test_game_list_shows_only_name_and_player_range():
    text = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "`${config.game_name} (${config.min_players}-${config.max_players} players)`" in text
    assert "deck_size" not in text

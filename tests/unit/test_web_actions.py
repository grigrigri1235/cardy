"""Text checks for the action bar and the page script (#148); no Node is available."""

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[2] / "src" / "cardy" / "ui" / "web" / "static"


def source(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "export", ["renderActions", "renderChoice", "renderPublicState", "renderTags"]
)
def test_actions_module_exports_its_functions(export):
    assert re.search(rf"export function {export}\(", source("renderers/actions.js"))


def test_actions_module_never_parses_html():
    assert not re.search(
        r"innerHTML|outerHTML|insertAdjacentHTML", source("renderers/actions.js")
    )


@pytest.mark.parametrize("name", ["actions", "cards", "zones"])
def test_page_script_imports_the_renderers(name):
    assert f'from "./renderers/{name}.js"' in source("app.js")


def test_page_script_has_no_copies_or_old_state_adapter():
    text = source("app.js")
    assert "@v02-compat" not in text
    assert not re.search(r"function (renderCard|renderZone|renderActions|renderTags)\b", text)

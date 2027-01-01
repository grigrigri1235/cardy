"""Audit that keeps the rules of any one game out of the core code (#130).

Python files under ``src/cardy`` are read as AST, so ``#`` comments are not
scanned but docstrings are. JS files under ``ui/web/static`` are read as text.
Known leaks are listed in ``ALLOWLIST`` until the issue named there removes
them; #152 empties the list and drops the ``@v02-compat`` skip.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import NamedTuple

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "cardy"


class Leak(NamedTuple):
    rel_path: str
    line: int
    rule: str
    text: str


# Path under src/cardy/ -> rules that file may still break. Temporary.
# An entry that no longer matches anything fails the audit, so delete it in the
# same change that removes the leak.
ALLOWLIST: dict[str, set[str]] = {
    # #130 rewords the docstring that names a game and its module. Delete these
    # two rules in that change; HOOK_NAMES stays until #141.
    "contracts/config.py": {"game-name", "games-path", "legacy-symbol"},
    # #141 deletes the DEPRECATED constants, their exports and contracts/hooks.py.
    "contracts/__init__.py": {"legacy-symbol"},
    "contracts/engine.py": {"legacy-symbol"},
    "contracts/hooks.py": {"game-name", "legacy-symbol"},
    "protocol/messages.py": {"legacy-symbol"},
    # #133 replaces the engine pipeline that uses ACTION_PASS.
    "engine/rules.py": {"legacy-symbol"},
    # #135 deletes games/ and the Python hooks.
    "games/president.py": {"game-name", "legacy-symbol"},
    "engine/hooks.py": {"importlib"},
    "engine/default_hooks.py": {"legacy-symbol"},
    # #136 makes the router and client generic.
    "networking/client.py": {"legacy-symbol"},
    "networking/router.py": {"legacy-symbol"},
    # #137 makes the serializer canonical.
    "networking/serializer.py": {"legacy-symbol"},
    # #138 makes the console UI data-driven.
    "ui/table_screen.py": {"card-attribute", "legacy-symbol"},
}


def _words(*words: str) -> str:
    """Match any of the words, where ``_`` and punctuation separate words."""
    return rf"(?<![A-Za-z0-9])(?:{'|'.join(words)})(?![A-Za-z0-9])"


_GAME_NAME = re.compile(_words("taki", "president", "uno", "poker"), re.IGNORECASE)
_LEGACY = re.compile(
    _words(
        "change_color",
        "has_passed",
        "passed_player_ids",
        "ACTION_PASS",
        "PLAY_CARD",
        "HOOK_NAMES",
    )
    + r"|\[PASSED\]"
)
_GAMES_STRING = re.compile(r"games/|cardy\.games")
_CARD_ATTRIBUTES = {"rank", "suit", "color"}

_JS_RULES = (
    ("games-path", re.compile(r"games/")),
    ("dynamic-code", re.compile(r"(?<![\w$])eval\s*\(|\bnew\s+Function\b")),
    ("game-name", _GAME_NAME),
    (
        "card-attribute",
        re.compile(
            r"\.(?:rank|suit|color)(?![\w$])"
            r"""|\[\s*(['"`])(?:rank|suit|color)\1\s*\]"""
        ),
    ),
    (
        "card-value",
        re.compile(
            r"""(?:[=!]==?|\bcase)\s*(['"`])stop\1"""
            r"""|(['"`])stop\2\s*[=!]="""
        ),
    ),
    ("legacy-symbol", _LEGACY),
)
_COMPAT_BLOCK = re.compile(
    r"//[ \t]*@v02-compat-start\b.*?//[ \t]*@v02-compat-end\b", re.DOTALL
)


def _names(node: ast.AST) -> list[str]:
    """Return the identifiers that this node itself spells out."""
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.keyword):
        return [node.arg] if node.arg else []
    if isinstance(node, ast.alias):
        return [node.name, node.asname or ""]
    if isinstance(node, ast.ImportFrom):
        return [node.module or ""]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return [node.name or ""]
    if isinstance(node, ast.MatchMapping):
        return [node.rest or ""]
    return []


def _imported_modules(node: ast.AST, rel_path: str) -> list[str]:
    """Return the absolute module names an import statement may load."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = node.module or ""
    if node.level:
        package = ["cardy", *rel_path.split("/")[:-1]]
        package = package[: len(package) - node.level + 1]
        base = ".".join([*package, base] if base else package)
    return [base, *(f"{base}.{alias.name}" for alias in node.names)]


def _is_text(node: ast.AST | None, *values: str) -> bool:
    return isinstance(node, ast.Constant) and node.value in values


def _stop_operands(node: ast.AST) -> list[ast.AST]:
    """Return the places in this node where ``"stop"`` would be a card value."""
    if isinstance(node, ast.Compare):
        return [node.left, *node.comparators]
    if isinstance(node, ast.MatchValue):
        return [node.value]
    if isinstance(node, ast.Dict):
        return [key for key in node.keys if key is not None]
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return list(node.elts)
    return []


def find_python_leaks(source: str, rel_path: str) -> list[Leak]:
    """Return the leaks in one Python file, given its path under src/cardy."""
    lines = source.split("\n")
    found: set[Leak] = set()

    def report(node: ast.AST, rule: str, text: str) -> None:
        # A long string or statement covers many lines: point at the right one.
        start = node.lineno
        hits = [
            number
            for number in range(start, (node.end_lineno or start) + 1)
            if text in lines[number - 1]
        ]
        for number in hits or [start]:
            found.add(Leak(rel_path, number, rule, text))

    for node in ast.walk(ast.parse(source, filename=rel_path)):
        modules = _imported_modules(node, rel_path)
        for module in modules:
            if module == "cardy.games" or module.startswith("cardy.games."):
                report(node, "games-path", "games")

        if rel_path.rsplit("/", 1)[-1] != "__main__.py":
            uses = isinstance(node, ast.Name) and node.id == "importlib"
            if uses or any(m.split(".")[0] == "importlib" for m in modules):
                report(node, "importlib", "importlib")

        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"eval", "exec"}
        ):
            report(node, "dynamic-code", node.func.id)

        texts = _names(node)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            texts = [node.value]
            for match in _GAMES_STRING.finditer(node.value):
                report(node, "games-path", match.group())
        for text in texts:
            for match in _GAME_NAME.finditer(text):
                report(node, "game-name", match.group())
            for match in _LEGACY.finditer(text):
                report(node, "legacy-symbol", match.group())

        if isinstance(node, ast.Attribute) and node.attr in _CARD_ATTRIBUTES:
            report(node, "card-attribute", node.attr)
        key = None
        if isinstance(node, ast.Subscript):
            key = node.slice
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
        ):
            key = node.args[0]
        if _is_text(key, *_CARD_ATTRIBUTES):
            report(key, "card-attribute", key.value)

        for operand in _stop_operands(node):
            if _is_text(operand, "stop"):
                report(operand, "card-value", "stop")

    return sorted(found)


def find_js_leaks(source: str, rel_path: str) -> list[Leak]:
    """Return the leaks in one JS file, given its path under src/cardy."""
    if rel_path.rsplit("/", 1)[-1] == "app.js":
        # Blank the old-protocol block but keep the line numbers.
        source = _COMPAT_BLOCK.sub(lambda m: "\n" * m.group().count("\n"), source)
    return [
        Leak(rel_path, number, rule, match.group())
        for number, line in enumerate(source.split("\n"), start=1)
        for rule, pattern in _JS_RULES
        for match in pattern.finditer(line)
    ]


def _scan_tree() -> list[Leak]:
    python_files = sorted(SOURCE_ROOT.rglob("*.py"))
    assert python_files, f"no Python files found under {SOURCE_ROOT}"
    js_files = sorted((SOURCE_ROOT / "ui" / "web" / "static").rglob("*.js"))
    leaks: list[Leak] = []
    for paths, find in ((python_files, find_python_leaks), (js_files, find_js_leaks)):
        for path in paths:
            rel_path = path.relative_to(SOURCE_ROOT).as_posix()
            leaks.extend(find(path.read_text(encoding="utf-8"), rel_path))
    return leaks


def test_core_code_has_no_new_game_specific_leaks() -> None:
    new = [
        f"src/cardy/{leak.rel_path}:{leak.line}: [{leak.rule}] {leak.text}"
        for leak in _scan_tree()
        if leak.rule not in ALLOWLIST.get(leak.rel_path, set())
    ]
    assert not new, "game-specific code leaked into the core:\n" + "\n".join(new)


def test_every_allowlist_entry_still_matches_a_leak() -> None:
    present = {(leak.rel_path, leak.rule) for leak in _scan_tree()}
    stale = [
        f"{rel_path}: {rule}"
        for rel_path, rules in sorted(ALLOWLIST.items())
        for rule in sorted(rules)
        if (rel_path, rule) not in present
    ]
    assert not stale, "delete these stale ALLOWLIST entries:\n" + "\n".join(stale)


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("import cardy.games.president", "games-path"),
        ("from cardy import games", "games-path"),
        ("from ..games import president", "games-path"),
        ('PATH = "games/rules.py"', "games-path"),
        ('NAME = "cardy.games"', "games-path"),
        ("import importlib", "importlib"),
        ("from importlib.util import find_spec", "importlib"),
        ('importlib.import_module("x")', "importlib"),
        ('eval("1")', "dynamic-code"),
        ('exec("pass")', "dynamic-code"),
        ('GAME = "Taki"', "game-name"),
        ("president_rules = 1", "game-name"),
        ("def load_uno(): pass", "game-name"),
        ('"""Settings for a poker table."""', "game-name"),
        ("card.rank", "card-attribute"),
        ("card.suit", "card-attribute"),
        ("card.color", "card-attribute"),
        ('card["rank"]', "card-attribute"),
        ('card.get("color")', "card-attribute"),
        ('value == "stop"', "card-value"),
        ('value in ("stop", "plus")', "card-value"),
        ('match value:\n    case "stop": pass', "card-value"),
        ('EFFECTS = {"stop": 1}', "card-value"),
        ('VALUES = ["stop"]', "card-value"),
        ("change_color()", "legacy-symbol"),
        ("player.has_passed = True", "legacy-symbol"),
        ("state.passed_player_ids", "legacy-symbol"),
        ("ACTION_PASS = 1", "legacy-symbol"),
        ('KIND = "PLAY_CARD"', "legacy-symbol"),
        ("HOOK_NAMES = ()", "legacy-symbol"),
        ('label = f"{name} [PASSED]"', "legacy-symbol"),
    ],
)
def test_bad_python_is_reported(source: str, rule: str) -> None:
    rules = {leak.rule for leak in find_python_leaks(source, "engine/sample.py")}
    assert rule in rules, f"expected a {rule} leak in: {source}"


@pytest.mark.parametrize(
    "source",
    [
        "stop()",
        "server.stop",
        "server.stop()",
        "stop_event = _stop_flag = None",
        'log("Server stopped")',
        'action = "stop"',
        "import uvicorn",
        "unopened = 1",
        "style.backgroundColor = style.colors",
        "# taki card.rank games/ HOOK_NAMES",
    ],
)
def test_harmless_python_is_not_reported(source: str) -> None:
    assert find_python_leaks(source, "engine/sample.py") == []


def test_importlib_is_allowed_in_main_module() -> None:
    source = "import importlib\nimportlib.import_module('x')"
    assert find_python_leaks(source, "__main__.py") == []


def test_python_leak_names_the_file_and_line_inside_a_docstring() -> None:
    source = 'def f():\n    """First line.\n\n    Used by taki.\n    """'
    assert find_python_leaks(source, "engine/sample.py") == [
        Leak("engine/sample.py", 4, "game-name", "taki")
    ]


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ('fetch("games/x");', "games-path"),
        ("eval(text);", "dynamic-code"),
        ("const f = new Function(text);", "dynamic-code"),
        ("// the Taki table", "game-name"),
        ("card.rank;", "card-attribute"),
        ("if (card.suit) {}", "card-attribute"),
        ('node.style.color = "red";', "card-attribute"),
        ('card["color"];', "card-attribute"),
        ('if (v === "stop") {}', "card-value"),
        ("if (v != 'stop') {}", "card-value"),
        ('if ("stop" == v) {}', "card-value"),
        ('case "stop":', "card-value"),
        ("send(ACTION_PASS);", "legacy-symbol"),
        ('tag = "[PASSED]";', "legacy-symbol"),
    ],
)
def test_bad_js_is_reported_with_its_line(source: str, rule: str) -> None:
    leaks = find_js_leaks(f"'use strict';\n{source}\n", "ui/web/static/sample.js")
    assert (2, rule) in {(leak.line, leak.rule) for leak in leaks}, source


@pytest.mark.parametrize(
    "source",
    [
        "stop();",
        "server.stop();",
        "let stop_event, _stop_flag;",
        'log("Server stopped");',
        "// uvicorn, unopened",
        "node.style.backgroundColor = theme.colors;",
        'node.style.setProperty("color", accent);',
    ],
)
def test_harmless_js_is_not_reported(source: str) -> None:
    assert find_js_leaks(source, "ui/web/static/sample.js") == []


def test_only_the_compat_block_of_app_js_is_skipped() -> None:
    source = (
        "// @v02-compat-start\ncard.rank;\n// @v02-compat-end\ncard.suit;\n"
    )

    def lines(text: str, name: str) -> list[int]:
        return [leak.line for leak in find_js_leaks(text, f"ui/web/static/{name}")]

    assert lines(source, "app.js") == [4]
    assert lines(source, "other.js") == [2, 4]
    assert lines("// @v02-compat-start\ncard.rank;\n", "app.js") == [2]

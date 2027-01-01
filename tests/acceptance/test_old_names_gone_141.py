"""#141: the deprecated names, modules, message type and config key are gone.

The old words are spelled with a ``~`` that is removed at run time, so that
this file does not show up in its own word search.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from tests.acceptance.t4_harness import ScriptedEngine, session, start

ROOT = Path(__file__).resolve().parents[2]


def w(text: str) -> str:
    return text.replace("~", "")


# --- 141-1: the word search -------------------------------------------------

SEARCHED = ["src", "tests", "configs", ".github", "README.md", "pyproject.toml"]
IMPORT_LIB = w("import~lib")
WORDS = [
    w(word)
    for word in (
        "cardy.~games", "engine.~hooks", "default~_hooks", "contracts.~hooks",
        "fake~_hooks", "import~lib", "_has~_hooks", "send_play~_card",
        "send~_pass", "_PASS~_COMMAND", "has~_passed", "passed_player~_ids",
        "HOOK~_NAMES", "[PASS~ED]", '"hoo~ks"',
    )
]

# The audit has to spell the words it forbids. Only these exact lines may.
AUDIT = "tests/unit/test_zero_leak_audit.py"
AUDIT_LINES = {
    w(line)
    for line in (
        '"has~_passed",',
        '"passed_player~_ids",',
        '"HOOK~_NAMES",',
        'if module == "cardy.~games" or module.startswith("cardy.~games."):',
        'uses = isinstance(node, ast.Name) and node.id == "import~lib"',
        'if uses or any(m.split(".")[0] == "import~lib" for m in modules):',
        'report(node, "import~lib", "import~lib")',
        '("import cardy.~games.president", "games-path"),',
        "('NAME = \"cardy.~games\"', \"games-path\"),",
        '("import import~lib", "import~lib"),',
        '("from import~lib.util import find_spec", "import~lib"),',
        "('import~lib.import_module(\"x\")', \"import~lib\"),",
        '("player.has~_passed = True", "legacy-symbol"),',
        '("state.passed_player~_ids", "legacy-symbol"),',
        '("HOOK~_NAMES = ()", "legacy-symbol"),',
        "('label = f\"{name} [PASS~ED]\"', \"legacy-symbol\"),",
        '"# taki card.rank games/ HOOK~_NAMES",',
        "def test_import~lib_is_allowed_in_main_module() -> None:",
        "source = \"import import~lib\\nimport~lib.import_module('x')\"",
        "('tag = \"[PASS~ED]\";', \"legacy-symbol\"),",
    )
}


def allowed(path: str, text: str, word: str) -> bool:
    if path == AUDIT:
        return text.strip() in AUDIT_LINES
    return path == "src/cardy/__main__.py" and word == IMPORT_LIB


@pytest.mark.parametrize("word", WORDS)
def test_repo_has_no_reference_to_the_old_name(word: str) -> None:
    done = subprocess.run(
        ["git", "grep", "-n", "-I", "-F", "-e", word, "--", *SEARCHED],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    assert done.returncode in (0, 1), "git grep failed:\n" + done.stderr
    left = []
    for hit in done.stdout.splitlines():
        path, _, text = hit.split(":", 2)
        if not allowed(path, text, word):
            left.append(hit)
    assert not left, f"#141: remove every reference to {word!r}:\n" + "\n".join(left)


# --- 141-2: removed modules and names ---------------------------------------


@pytest.mark.parametrize(
    "module",
    [
        w(name)
        for name in (
            "cardy.contracts.~hooks", "tests.doubles.fake~_hooks", "cardy.engine.~hooks",
            "cardy.engine.default~_hooks", "cardy.~games",
        )
    ],
)
def test_removed_module_cannot_be_imported(module: str) -> None:
    with pytest.raises(ImportError):
        __import__(module)


ENGINE_NAMES = ("ACTION_PLAY", "ACTION_PASS", "PlayCardAction", "CUSTOM_STATE_PASSED_PLAYERS")
HOOK_TYPES = (
    "ApplyActionHook", "CheckEndHook", "NextTurnHook", "PlayerRemovedHook",
    "RulesHooks", "ValidateActionHook",
)
REMOVED_NAMES = [
    *[("cardy.contracts.engine", name) for name in ENGINE_NAMES],
    *[("cardy.contracts", name) for name in (*ENGINE_NAMES, *HOOK_TYPES, w("HOOK~_NAMES"))],
    ("cardy.contracts.config", w("HOOK~_NAMES")),
    ("cardy.protocol.messages", "PLAYER_FIELD_HAS_PASSED"),
    ("cardy.protocol", "PLAYER_FIELD_HAS_PASSED"),
]


@pytest.mark.parametrize("module,name", REMOVED_NAMES)
def test_removed_name_cannot_be_imported(module: str, name: str) -> None:
    with pytest.raises(ImportError):
        exec(f"from {module} import {name}", {})


@pytest.mark.parametrize("method", [w("send_play~_card"), "send_play", w("send~_pass")])
def test_client_has_no_old_send_method(method: str) -> None:
    from cardy.networking.client import CardyClient

    assert not hasattr(CardyClient, method), f"#141: delete CardyClient.{method}"


@pytest.mark.parametrize("name", ["custom_state", "passed_players", w("passed_player~_ids")])
def test_game_state_has_no_shim(name: str) -> None:
    from cardy.engine.model import GameState, make_state

    fields = {f.name for f in dataclasses.fields(GameState)}
    assert name not in fields and not hasattr(make_state(), name), f"#141: delete GameState.{name}"


# --- 141-2: PLAY_CARD is an unknown type ------------------------------------


def test_message_type_has_no_play_card() -> None:
    from cardy.protocol.messages import MessageType

    assert "PLAY_CARD" not in MessageType.__members__, "#141: delete MessageType.PLAY_CARD"
    assert "PLAY_CARD" not in [member.value for member in MessageType]


def answer_to(msg_type: str) -> tuple[str, object]:
    """What the server says to one message of this type in a running game."""
    engine = ScriptedEngine()
    with session(engine) as players:
        start(players)
        players[0].send(msg_type, {"card_id": "HIDID11Z"})
        reply = players[0].next()
    assert engine.actions == [], f"#141: {msg_type} must not reach the engine"
    return reply["type"], reply["payload"].get("code")


def test_play_card_message_is_answered_like_any_unknown_type() -> None:
    assert answer_to("PLAY_CARD") == answer_to("NO_SUCH_TYPE")


# --- 141-2: the config key --------------------------------------------------


@pytest.mark.parametrize("value", [None, {}, {"validate_action": "builtins:print"}])
def test_hooks_key_in_a_config_is_rejected(value: object) -> None:
    raw = json.loads((ROOT / "configs" / "sample.json").read_text(encoding="utf-8"))
    raw[w("hoo~ks")] = value
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(raw)


def test_game_config_has_no_hooks_field() -> None:
    assert w("hoo~ks") not in {f.name for f in dataclasses.fields(GameConfig)}


# --- section 9: handle_action takes only GameAction -------------------------


@pytest.mark.parametrize(
    "module,cls",
    [("cardy.contracts.engine", "GameEngineProtocol"), ("cardy.engine.adapter", "EngineAdapter")],
)
def test_handle_action_is_typed_for_game_action_only(module: str, cls: str) -> None:
    owner = getattr(__import__(module, fromlist=[cls]), cls)
    first = list(inspect.signature(owner.handle_action).parameters.values())[1]
    annotation = getattr(first.annotation, "__name__", first.annotation)
    assert str(annotation).strip("'\"") == "GameAction", (
        f"#141: {cls}.handle_action must take only GameAction, not {annotation}"
    )


def test_engine_refuses_an_action_that_is_not_a_game_action() -> None:
    from cardy.engine.adapter import make_engine

    engine = make_engine(GameConfig.from_json_file(ROOT / "configs" / "sample.json"))
    state = engine.start_game([("player-1", "Alice"), ("player-2", "Bob")])
    active = next(p for p in state.players if p.player_id == state.active_player_id)
    old = SimpleNamespace(player_id=active.player_id, card_id=active.hand.cards[0].card_id)
    with pytest.raises(Exception):
        engine.handle_action(old)
    assert engine.get_state() == state, "a refused action must not change the state"

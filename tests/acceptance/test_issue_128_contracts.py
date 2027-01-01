"""Acceptance tests for issue #128: shared types, wire names and config load checks."""

from __future__ import annotations

import ast
import copy
import dataclasses
import importlib
import json
import pickle
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "cardy"
PLAYERS = [("player-1", "Alice"), ("player-2", "Bob")]


def need(module: str, name: str) -> Any:
    mod = importlib.import_module(module)
    assert hasattr(mod, name), f"#128: {module} must define {name}"
    return getattr(mod, name)


def engine_type(name: str) -> Any:
    return need("cardy.contracts.engine", name)


def base(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "deck_size": 4,
        "initial_hand_size": 1,
        "min_players": 2,
        "max_players": 2,
    }
    data.update(extra)
    return data


DECK = [
    {"color": "red", "value": "1"},
    {"color": "blue", "value": "2"},
    {"color": "red", "value": "stop"},
    {"value": "wild"},
]


def load(data: dict[str, Any]) -> GameConfig:
    try:
        return GameConfig.from_dict(data)
    except InvalidConfigError as exc:
        pytest.fail(f"#128: this config must load, but was rejected: {exc}")


# --- value types ---------------------------------------------------------


def test_available_action_defaults_and_frozen() -> None:
    cls = engine_type("AvailableAction")
    action = cls(action_type="draw", label="Draw")
    assert action.playable_card_ids == ()
    assert (action.min_cards, action.max_cards) == (0, 0)
    assert dict(action.params_schema) == {}
    with pytest.raises(dataclasses.FrozenInstanceError):
        action.label = "x"


def test_available_action_freezes_containers_and_is_hashable() -> None:
    cls = engine_type("AvailableAction")
    schema = {"n": {"type": "integer", "min": 1}}
    action = cls("play", "Play", ["c1", "c2"], 1, 2, schema)
    schema["n"]["min"] = 99
    assert action.playable_card_ids == ("c1", "c2"), "lists must become tuples"
    assert action.params_schema["n"]["min"] == 1, "params_schema must be copied"
    with pytest.raises(TypeError):
        action.params_schema["n"]["min"] = 5
    hash(action)


@pytest.mark.parametrize(
    "bad",
    [
        {"action_type": ""},
        {"label": ""},
        {"min_cards": -1},
        {"max_cards": -1},
        {"min_cards": 2, "max_cards": 1},
    ],
)
def test_available_action_rejects_bad_values_with_value_error(bad: dict) -> None:
    cls = engine_type("AvailableAction")
    with pytest.raises(ValueError):
        cls(**{"action_type": "play", "label": "Play", **bad})


def test_choice_option_and_pending_choice() -> None:
    option_cls = engine_type("ChoiceOption")
    choice_cls = engine_type("PendingChoice")
    option = option_cls("red", "Red")
    assert option.accent_hex is None
    choice = choice_cls("choose_color", "player-1", "Choose a color")
    assert choice.options == ()
    full = choice_cls("choose_color", "player-1", "Choose a color", [option])
    assert full.options == (option,), "lists must become tuples"
    with pytest.raises(dataclasses.FrozenInstanceError):
        full.prompt = "x"
    with pytest.raises(dataclasses.FrozenInstanceError):
        option.value = "x"


@pytest.mark.parametrize("value,label", [("", "Red"), ("red", "")])
def test_choice_option_rejects_empty_text(value: str, label: str) -> None:
    cls = engine_type("ChoiceOption")
    with pytest.raises(ValueError):
        cls(value, label)


def test_action_choose_constant() -> None:
    assert engine_type("ACTION_CHOOSE") == "choose"


def test_last_action_has_summary_and_details_after_the_old_fields() -> None:
    cls = engine_type("LastAction")
    old = cls("player-1", "Alice", "pass", ())
    assert getattr(old, "summary", None) == "", "LastAction.summary must default to ''"
    assert dict(old.details) == {}
    details = {"drawn": 2, "list": [1]}
    new = cls("player-1", "Alice", "draw", (), "Alice drew 2", details)
    details["drawn"] = 9
    assert new.summary == "Alice drew 2"
    assert new.details["drawn"] == 2, "details must be copied and frozen"
    with pytest.raises(TypeError):
        new.details["drawn"] = 3
    with pytest.raises(dataclasses.FrozenInstanceError):
        new.summary = "x"
    hash(new)


@pytest.mark.parametrize("clone", [copy.deepcopy, lambda x: pickle.loads(pickle.dumps(x))])
def test_available_action_and_last_action_survive_deepcopy_and_pickle(clone) -> None:
    action = engine_type("AvailableAction")(
        "play",
        "Play",
        ("c1",),
        1,
        1,
        {"c": {"type": "option", "options": [{"value": "a", "label": "A"}]}},
    )
    last = engine_type("LastAction")(
        "player-1", "Alice", "play", (), "done", {"a": {"b": [1]}}
    )
    assert clone(action) == action
    assert clone(last) == last


def test_new_names_are_exported() -> None:
    engine = importlib.import_module("cardy.contracts.engine")
    missing = {
        "AvailableAction",
        "ChoiceOption",
        "PendingChoice",
        "ACTION_CHOOSE",
        "LastAction",
    } - set(engine.__all__)
    assert not missing, f"#128: add to contracts.engine.__all__: {sorted(missing)}"


# --- protocols and states ------------------------------------------------

STATE_MEMBERS = (
    "phase",
    "players",
    "table",
    "active_player_id",
    "winner_id",
    "last_action",
    "public_state",
    "available_actions",
    "pending_choice",
    "card_display",
    "game_name",
)


def _member(*_args: Any) -> None:
    """Stand-in for any protocol member (a None method would not count)."""


@pytest.mark.parametrize(
    "protocol,members",
    [
        ("GameStateProtocol", STATE_MEMBERS),
        ("PlayerProtocol", ("player_id", "username", "hand", "tags")),
        ("CardProtocol", ("card_id", "to_dict", "attributes")),
    ],
)
def test_protocol_requires_each_new_member(protocol: str, members: tuple) -> None:
    proto = engine_type(protocol)
    full = type("Full", (), {m: _member for m in members})()
    assert isinstance(full, proto), f"{protocol} requires more than {members}"
    added = {"tags", "attributes"} | set(STATE_MEMBERS[5:])
    for name in added.intersection(members):
        partial = type("Partial", (), {m: _member for m in members if m != name})()
        assert not isinstance(partial, proto), f"{protocol} must declare {name}"


def _check_new_state_defaults(
    state: Any, game_name: str, action_types: tuple[str, ...] = ()
) -> None:
    for name in STATE_MEMBERS:
        assert hasattr(state, name), f"#128: state must have {name}"
    public = state.public_state
    assert public["draw_pile_count"] is None
    assert public["turn_direction"] == 1
    assert dict(public["fields"]) == {}
    with pytest.raises(TypeError):
        public["turn_direction"] = -1
    offered = sorted(action.action_type for action in state.available_actions)
    assert offered == sorted(action_types), f"expected actions {action_types}"
    assert state.pending_choice is None
    assert state.card_display is None
    assert state.game_name == game_name
    assert isinstance(state, engine_type("GameStateProtocol"))
    for player in state.players:
        assert tuple(player.tags) == (), "players need tags, empty by default"
        assert isinstance(player, engine_type("PlayerProtocol"))
        for card in player.hand.cards:
            assert isinstance(card, engine_type("CardProtocol"))


def test_real_engine_state_satisfies_protocols_with_defaults() -> None:
    from cardy.engine.adapter import make_engine

    config = GameConfig.from_json_file(ROOT / "configs" / "sample.json")
    state = make_engine(config).start_game(PLAYERS)
    hand = tuple(card.card_id for card in state.players[0].hand.cards)
    assert len(hand) == config.initial_hand_size
    play = engine_type("AvailableAction")("play", "Play", hand, 1, 1)
    _check_new_state_defaults(state, config.game_name, ("play",))
    assert tuple(state.available_actions) == (play,)


def test_fake_engine_state_satisfies_protocols_with_defaults() -> None:
    from tests.doubles.fake_engine import FakeGameEngine

    state = FakeGameEngine().start_game(PLAYERS)
    _check_new_state_defaults(state, "cardy", ("play", "pass"))


def test_state_card_display_and_game_name_come_from_config() -> None:
    from cardy.engine.adapter import make_engine

    display = {"label_template": "{value}"}
    config = load(base(game_name="mine", deck=DECK, card_display=display))
    state = make_engine(config).start_game(PLAYERS)
    assert getattr(state, "game_name", None) == "mine"
    assert dict(state.card_display) == display


def test_no_hidden_getattr_for_last_action_in_src() -> None:
    pattern = re.compile(r"getattr\(\s*[\w.]+\s*,\s*[\"']last_action[\"']")
    hits = [
        str(p.relative_to(ROOT))
        for p in SRC.rglob("*.py")
        if pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert not hits, f"#128: read state.last_action directly, not with getattr: {hits}"


# --- GameConfig.rules ----------------------------------------------------


def test_rules_is_optional_and_defaults_to_none() -> None:
    config = load(base())
    assert hasattr(config, "rules"), "#128: GameConfig needs a rules field"
    assert config.rules is None
    assert "rules" not in config.to_dict()
    assert load(base(rules=None)).rules is None


def test_rules_content_is_opaque_frozen_and_round_trips() -> None:
    rules = {"anything": {"goes": [1, True, None, "x"]}, "actions": 5}
    config = load(base(rules=rules))
    assert config.to_dict()["rules"] == rules
    assert GameConfig.from_dict(config.to_dict()) == config
    with pytest.raises(TypeError):
        config.rules["actions"] = 6
    hash(config)
    assert pickle.loads(pickle.dumps(config)) == config
    assert copy.deepcopy(config) == config


@pytest.mark.parametrize("bad", [[], ["a"], "rules", 3, True])
def test_rules_rejects_non_objects(bad: Any) -> None:
    load(base(rules={}))
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(base(rules=bad))


def test_contracts_never_import_the_interpreter() -> None:
    for path in (SRC / "contracts").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{a.name}" for a in node.names]
            else:
                continue
            assert not any("interpreter" in n for n in names), f"{path.name}: {names}"
    code = (
        "import sys, cardy.contracts.config, cardy.contracts.engine;"
        "sys.exit(any(m.startswith('cardy.interpreter') for m in sys.modules))"
    )
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT).returncode == 0


@pytest.mark.parametrize("name", ["sample.json", "president.json"])
def test_existing_configs_still_load(name: str) -> None:
    GameConfig.from_json_file(ROOT / "configs" / name)


def test_legacy_president_shape_with_hooks_still_loads(tmp_path: Path) -> None:
    deck = [
        {"rank": r, "suit": s}
        for s in ("clubs", "diamonds", "hearts", "spades")
        for r in "2 3 4 5 6 7 8 9 10 J Q K A".split()
    ]
    data = base(
        game_name="president",
        deck_size=52,
        initial_hand_size=13,
        max_players=4,
        end_condition="empty_hand",
        max_turns=None,
        shuffle_seed=None,
        deck=deck,
        hooks={"validate_action": "cardy.games.president:validate_action"},
    )
    path = tmp_path / "president.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert len(GameConfig.from_json_file(path).deck) == 52


# --- deck: mixed attributes and groups -----------------------------------


def test_cards_may_have_different_attribute_names_end_to_end() -> None:
    from cardy.engine.adapter import make_engine

    config = load(base(initial_hand_size=2, deck=DECK))
    state = make_engine(config).start_game(PLAYERS)
    dealt = [
        dict(c.attributes) for p in state.players for c in p.hand.cards
    ]
    assert sorted(dealt, key=str) == sorted(DECK, key=str)


GROUPS = {
    "groups": [
        {"for_each": {"a": ["1", "2"], "b": ["x", "y"]}, "copies": 2},
        {"attributes": {"b": "w"}, "copies": 4},
    ]
}


def test_groups_example_expands_in_order() -> None:
    config = load(base(deck_size=12, deck=GROUPS))
    expected = [
        {"a": a, "b": b}
        for a in ("1", "2")
        for b in ("x", "y")
        for _ in range(2)
    ] + [{"b": "w"}] * 4
    assert [dict(c) for c in config.deck] == expected
    assert config.to_dict()["deck"] == expected
    assert GameConfig.from_dict(config.to_dict()) == config
    assert copy.deepcopy(config) == config


def test_group_combines_fixed_attributes_and_defaults_to_one_copy() -> None:
    deck = {"groups": [{"attributes": {"k": "n"}, "for_each": {"v": ["1", "2", "3", "4"]}}]}
    config = load(base(deck=deck))
    assert [dict(c) for c in config.deck] == [
        {"k": "n", "v": v} for v in "1234"
    ]


def test_taki_shaped_groups_deck_and_card_display_load() -> None:
    data = base(
        game_name="taki",
        deck_size=92,
        initial_hand_size=8,
        max_players=4,
        rules={"vars": {"active_color": None}},
        deck={
            "groups": [
                {
                    "for_each": {
                        "color": ["red", "blue", "green", "yellow"],
                        "value": "1 3 4 5 6 7 8 9 stop reverse plus".split(),
                    },
                    "copies": 2,
                },
                {"attributes": {"value": "change_color"}, "copies": 4},
            ]
        },
        card_display={
            "corner_template": "{value}",
            "center_template": "{value}",
            "short_template": "{color} {value}",
            "label_template": "{color} {value}",
            "display_maps": {"value": {"stop": "STOP", "change_color": "WILD"}},
            "center_maps": {"value": {"stop": "⊘"}},
            "badge_map": {"value": {"stop": "SKIP", "plus": ["+TURN", "MORE"]}},
            "accent_attr": "color",
            "accent_colors": {"red": "#99221e", "default": "#5c3b6e"},
        },
    )
    assert len(load(data).deck) == 92


def test_groups_count_must_equal_deck_size() -> None:
    load(base(deck_size=12, deck=GROUPS))
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(base(deck_size=13, deck=GROUPS))


ONE = {"attributes": {"v": "1"}, "copies": 4}


@pytest.mark.parametrize(
    "deck",
    [
        {},
        {"groups": []},
        {"groups": ONE},
        {"groups": "x"},
        {"groups": ["x"]},
        {"groups": [ONE], "extra": 1},
        {"cards": [ONE]},
        {"groups": [{**ONE, "colour": "red"}]},
        {"groups": [{"copies": 4}]},
        {"groups": [{**ONE, "for_each": {"v": ["2"]}}]},
        {"groups": [{"attributes": {"card_id": "x"}, "copies": 4}]},
        {"groups": [{"for_each": {"card_id": ["1", "2", "3", "4"]}}]},
        *[{"groups": [{**ONE, "copies": c}]} for c in (0, -1, "4", 4.0)],
        {"groups": [{"for_each": {"v": ["1", "2", "3", "4"]}, "copies": True}]},
        {"groups": [{"for_each": {"v": ["1", "1"]}, "copies": 2}]},
        *[
            {"groups": [{"attributes": a, "copies": 4}]}
            for a in (["v"], "v", {"v": ""}, {"": "1"}, {"v": 1})
        ],
        *[
            {"groups": [{"for_each": f, "copies": 4}]}
            for f in (["v"], {"v": []}, {"v": "1"}, {"v": [""]}, {"v": [1]})
        ],
    ],
    ids=repr,
)
def test_bad_groups_deck_is_rejected(deck: Any) -> None:
    load(base(deck={"groups": [ONE]}))
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(base(deck=deck))


# --- card_display --------------------------------------------------------


def display_config(display: Any, deck: Any = DECK) -> dict[str, Any]:
    return base(deck=deck, card_display=display)


def test_card_display_is_optional() -> None:
    config = load(base(deck=DECK))
    assert hasattr(config, "card_display"), "#128: GameConfig needs card_display"
    assert config.card_display is None
    assert "card_display" not in config.to_dict()
    assert load(display_config(None)).card_display is None


def test_card_display_is_frozen_and_round_trips() -> None:
    display = {
        "symbol_maps": {"color": {"red": "R"}},
        "accent_attr": "color",
        "accent_colors": {"red": "#AbCdEf"},
    }
    config = load(display_config(display))
    assert config.to_dict()["card_display"] == display
    assert GameConfig.from_dict(config.to_dict()) == config
    with pytest.raises(TypeError):
        config.card_display["accent_attr"] = "value"
    hash(config)
    assert pickle.loads(pickle.dumps(config)) == config
    assert copy.deepcopy(config) == config


@pytest.mark.parametrize(
    "display",
    [
        {},
        {"accent_colors": {"default": "#000000"}},
        {"display_maps": {"value": {"no-such-value": "x"}}},
        {"label_template": "plain text"},
    ],
    ids=repr,
)
def test_card_display_allowed_cases(display: dict) -> None:
    load(display_config(display))


TEMPLATES = ("corner_template", "center_template", "short_template", "label_template")
MAPS = ("display_maps", "center_maps", "symbol_maps", "badge_map")


BAD_DISPLAY: list[Any] = [
    [],
    "x",
    3,
    {"unknown_key": "x"},
    *[{t: bad} for t in TEMPLATES for bad in ("", 5, "{nope}")],
    *[{m: bad} for m in MAPS for bad in (
        [], {"value": []}, {"value": {"1": ""}}, {"value": {"1": 5}}, {"nope": {"1": "x"}}
    )],
    *[{"badge_map": {"value": {"1": bad}}} for bad in ([], [""], [5])],
    *[
        {"accent_colors": {"default": c}}
        for c in ("#fff", "123456", "#12345g", "#1234567", "red", "#123456\n", "", 5)
    ],
    {"accent_attr": "color", "accent_colors": []},
    {"accent_attr": "color", "accent_colors": {"red": "blue"}},
    {"accent_attr": "nope", "accent_colors": {"x": "#000000"}},
    {"accent_attr": 5, "accent_colors": {"x": "#000000"}},
    {"accent_attr": "color"},
    {"accent_colors": {"red": "#000000"}},
    *[{"label_template": t} for t in ("{value", "value}", "{{value}}", "{}", "{1x}")],
]


@pytest.mark.parametrize("display", BAD_DISPLAY, ids=repr)
def test_bad_card_display_is_rejected(display: Any) -> None:
    load(display_config({"label_template": "{color} {value}"}))
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(display_config(display))


@pytest.mark.parametrize(
    "display",
    [
        {"label_template": "{value}"},
        {"display_maps": {"value": {"1": "x"}}},
        {"accent_attr": "value", "accent_colors": {"1": "#000000"}},
    ],
    ids=repr,
)
def test_blank_deck_rejects_every_attribute_reference(display: dict) -> None:
    load(display_config({"label_template": "card"}, deck=None))
    with pytest.raises(InvalidConfigError):
        GameConfig.from_dict(display_config(display, deck=None))


# --- wire names and deprecated names -------------------------------------


@pytest.mark.parametrize(
    "name,value",
    [
        ("STATE_FIELD_LAST_ACTION", "last_action"),
        ("STATE_FIELD_PUBLIC_STATE", "public_state"),
        ("STATE_FIELD_PENDING_CHOICE", "pending_choice"),
        ("STATE_FIELD_ZONES", "zones"),
        ("PLAYER_FIELD_TAGS", "tags"),
        ("YOU_FIELD_AVAILABLE_ACTIONS", "available_actions"),
    ],
)
def test_wire_constant(name: str, value: str) -> None:
    assert need("cardy.protocol.messages", name) == value
    assert name in importlib.import_module("cardy.protocol.messages").__all__


DEPRECATED = [
    ("contracts/engine.py", r"^ACTION_PLAY\b"),
    ("contracts/engine.py", r"^ACTION_PASS\b"),
    ("contracts/engine.py", r"^class PlayCardAction\b"),
    ("contracts/engine.py", r"^CUSTOM_STATE_PASSED_PLAYERS\b"),
    ("contracts/config.py", r"^HOOK_NAMES\b"),
    ("protocol/messages.py", r"^\s+PLAY_CARD\b"),
    ("protocol/messages.py", r"^PLAYER_FIELD_HAS_PASSED\b"),
    ("contracts/hooks.py", None),
]


@pytest.mark.parametrize("path,definition", DEPRECATED)
def test_legacy_name_is_marked_deprecated(path: str, definition: str | None) -> None:
    text = (SRC / path).read_text(encoding="utf-8")
    marker = "DEPRECATED — remove in S3-G1"
    if definition is None:
        assert marker in text, f"{path} must carry '# {marker}'"
        return
    lines = text.splitlines()
    index = next(i for i, line in enumerate(lines) if re.search(definition, line))
    nearby = "\n".join(lines[max(0, index - 6) : index + 1])
    assert marker in nearby, f"{path}: mark {definition} with '# {marker}'"


def test_legacy_names_still_import() -> None:
    from cardy.contracts import hooks  # noqa: F401
    from cardy.contracts.config import HOOK_NAMES  # noqa: F401
    from cardy.contracts.engine import (  # noqa: F401
        ACTION_PASS,
        ACTION_PLAY,
        CUSTOM_STATE_PASSED_PLAYERS,
        PlayCardAction,
    )
    from cardy.protocol.messages import PLAYER_FIELD_HAS_PASSED, MessageType

    assert MessageType.PLAY_CARD

"""Hook loader (#71) and hook execution with fake hook modules (#74)."""

from __future__ import annotations

from typing import Any

import pytest

from cardy.contracts.config import HOOK_NAMES, GameConfig
from cardy.contracts.engine import GameAction, GamePhase
from cardy.contracts.errors import InvalidActionError, InvalidConfigError
from cardy.contracts.hooks import RulesHooks
from cardy.engine import default_hooks
from cardy.engine.adapter import EngineAdapter
from cardy.engine.hooks import DEFAULT_HOOKS, HookSet, load_hooks
from tests.doubles import fake_hooks

FAKE = "tests.doubles.fake_hooks"
PLAYERS = [("p1", "Alice"), ("p2", "Bob")]


def _config(hooks: dict[str, str] | None = None, **overrides: Any) -> GameConfig:
    values: dict[str, Any] = {
        "deck_size": 12,
        "initial_hand_size": 3,
        "min_players": 2,
        "max_players": 4,
        "shuffle_seed": 1,
        "hooks": hooks,
    }
    values.update(overrides)
    return GameConfig(**values)


def _all_fake() -> dict[str, str]:
    return {name: f"{FAKE}:{name}" for name in HOOK_NAMES}


@pytest.fixture(autouse=True)
def _clean_calls():
    fake_hooks.reset()
    yield
    fake_hooks.reset()


def _play(adapter: EngineAdapter, count: int = 1) -> GameAction:
    state = adapter.get_state()
    active = next(p for p in state.players if p.player_id == state.active_player_id)
    ids = [c.card_id for c in active.hand.cards[:count]]
    return GameAction(active.player_id, "play", {"card_ids": ids})


# --- load_hooks (#71) ---------------------------------------------------------


def test_hook_names_match_rules_hooks_protocol_members() -> None:
    members = {
        name
        for name in vars(RulesHooks)
        if not name.startswith("_") and callable(getattr(RulesHooks, name))
    }
    assert set(HOOK_NAMES) == members


def test_no_hooks_gives_the_default_set() -> None:
    assert load_hooks(_config(None)) is DEFAULT_HOOKS
    assert load_hooks(_config({})) == DEFAULT_HOOKS


def test_named_hooks_replace_defaults_and_others_stay() -> None:
    loaded = load_hooks(_config({"validate_action": f"{FAKE}:validate_action"}))
    assert isinstance(loaded, HookSet)
    assert loaded.validate_action is fake_hooks.validate_action
    assert loaded.apply_action is default_hooks.apply_action
    assert loaded.next_turn is default_hooks.next_turn
    assert loaded.check_end is default_hooks.check_end
    assert loaded.on_player_removed is default_hooks.on_player_removed


def test_all_hooks_can_be_replaced() -> None:
    loaded = load_hooks(_config(_all_fake()))
    for name in HOOK_NAMES:
        assert getattr(loaded, name) is getattr(fake_hooks, name)


@pytest.mark.parametrize(
    ("spec", "fragment"),
    [
        ("no_such_module_xyz:thing", "cannot import"),
        (f"{FAKE}:does_not_exist", "no attribute"),
        (f"{FAKE}:NOT_CALLABLE", "not callable"),
        (f"{FAKE}:CALLS", "not callable"),
    ],
)
def test_bad_hook_target_raises_invalid_config_error_naming_hook(
    spec: str, fragment: str
) -> None:
    with pytest.raises(InvalidConfigError) as excinfo:
        load_hooks(_config({"check_end": spec}))
    assert "check_end" in str(excinfo.value)
    assert fragment in str(excinfo.value)


def test_adapter_raises_invalid_config_error_for_bad_hook() -> None:
    with pytest.raises(InvalidConfigError):
        EngineAdapter(_config({"next_turn": "no_such_module_xyz:f"}))


def test_adapter_without_hooks_uses_default_hooks() -> None:
    adapter = EngineAdapter(_config(None))
    assert adapter._hooks is DEFAULT_HOOKS


# --- execution order, immutability, fallback (#74) -----------------------------


def test_play_runs_hooks_in_order_through_the_adapter() -> None:
    adapter = EngineAdapter(_config(_all_fake()))
    adapter.start_game(PLAYERS)
    fake_hooks.reset()  # the start already listed the offered actions
    adapter.handle_action(_play(adapter))
    pipeline = ["validate_action", "apply_action", "check_end", "next_turn"]
    assert fake_hooks.CALLS[:4] == pipeline
    assert set(fake_hooks.CALLS[4:]) <= {"validate_action"}


def test_pass_and_multi_card_reach_loaded_hooks() -> None:
    adapter = EngineAdapter(_config(_all_fake()))
    adapter.start_game(PLAYERS)
    adapter.handle_action(_play(adapter, 2))
    active = adapter.get_state().active_player_id
    adapter.handle_action(GameAction(active, "pass", {}))
    assert fake_hooks.CALLS.count("apply_action") == 2
    assert adapter.get_state().last_action.action_type == "pass"


def test_removal_runs_removed_hook_then_check_end() -> None:
    adapter = EngineAdapter(_config(_all_fake(), min_players=2))
    adapter.start_game([("p1", "A"), ("p2", "B"), ("p3", "C")])
    fake_hooks.reset()
    adapter.remove_player("p3")
    assert fake_hooks.CALLS[:2] == ["on_player_removed", "check_end"]
    assert set(fake_hooks.CALLS[2:]) <= {"validate_action"}


@pytest.mark.parametrize(
    ("hook_name", "bad", "calls"),
    [
        ("validate_action", "validate_rejecting", ["validate_action"]),
        ("apply_action", "apply_exploding", ["validate_action", "apply_action"]),
    ],
)
def test_raising_hook_keeps_adapter_state_and_stops_pipeline(
    hook_name: str, bad: str, calls: list[str]
) -> None:
    hooks = _all_fake()
    hooks[hook_name] = f"{FAKE}:{bad}"
    adapter = EngineAdapter(_config(hooks))
    adapter.start_game(PLAYERS)
    before = adapter.get_state()
    fake_hooks.reset()
    with pytest.raises(InvalidActionError):
        adapter.handle_action(_play(adapter))
    assert adapter.get_state() is before
    assert fake_hooks.CALLS == calls


def test_partial_hooks_fall_back_to_defaults_for_the_rest() -> None:
    adapter = EngineAdapter(_config({"check_end": f"{FAKE}:check_end"}))
    adapter.start_game(PLAYERS)
    # Default validate still rejects a pass.
    active = adapter.get_state().active_player_id
    with pytest.raises(InvalidActionError):
        adapter.handle_action(GameAction(active, "pass", {}))
    adapter.handle_action(_play(adapter))
    assert fake_hooks.CALLS == ["check_end"]
    assert adapter.get_state().phase is GamePhase.PLAYING


def test_config_without_hooks_plays_like_sprint_one() -> None:
    adapter = EngineAdapter(_config(None))
    adapter.start_game(PLAYERS)
    adapter.handle_action(_play(adapter))
    active = adapter.get_state().active_player_id
    with pytest.raises(InvalidActionError):
        adapter.handle_action(GameAction(active, "pass", {}))
    with pytest.raises(InvalidActionError):
        adapter.handle_action(_play(adapter, 2))
    assert fake_hooks.CALLS == []


def test_hosting_with_bad_hook_path_prints_error_not_traceback(tmp_path) -> None:
    import json

    from cardy.engine.adapter import make_engine
    from cardy.ui.start_screen import run_start_screen

    cfg = tmp_path / "bad_hooks.json"
    cfg.write_text(
        json.dumps(
            {
                "game_name": "bad",
                "deck_size": 12,
                "initial_hand_size": 3,
                "min_players": 2,
                "max_players": 4,
                "end_condition": "empty_hand",
                "max_turns": None,
                "shuffle_seed": None,
                "hooks": {"check_end": "no_such_module_xyz:f"},
            }
        ),
        encoding="utf-8",
    )
    answers = iter(["1", str(cfg), "Alice", "127.0.0.1", "0", "back", "3"])
    outputs: list[str] = []

    def input_fn(prompt: str = "") -> str:
        outputs.append(prompt)
        return next(answers)

    result = run_start_screen(
        engine_factory=make_engine, input_fn=input_fn, output_fn=outputs.append
    )

    assert result is None
    assert any(
        "Error starting host session" in line and "check_end" in line for line in outputs
    )

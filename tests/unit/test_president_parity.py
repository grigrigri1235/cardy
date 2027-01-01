"""The JSON rules of President and the sample game play like the Python rules.

Both sides get the same seed and the same random moves. The Python side runs on
the hook path (``games/president.py``, ``engine/default_hooks.py``). Goes away
with the Python rules.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from cardy.contracts import GameAction, GamePhase
from cardy.contracts.config import GameConfig
from cardy.contracts.errors import EngineError
from cardy.engine import rules
from cardy.engine.adapter import EngineAdapter
from cardy.engine.hooks import load_hooks
from cardy.interpreter.runtime import RuleInterpreter

CONFIGS = Path(__file__).resolve().parents[2] / "configs"
HOOK_MODULES = {
    "president": (
        "cardy.games.president",
        ("validate_action", "apply_action", "next_turn", "on_player_removed"),
    ),
    "sample": (
        "cardy.engine.default_hooks",
        ("validate_action", "apply_action", "next_turn", "check_end", "on_player_removed"),
    ),
}


def configs(game: str, seed: int, count: int) -> tuple[GameConfig, GameConfig]:
    """The Python-rules config and the JSON-rules config for one game."""
    data = GameConfig.from_json_file(CONFIGS / f"{game}.json").to_dict()
    data["shuffle_seed"] = seed
    # More seats than the shipped file allows, with hands that still fit.
    if count > data["max_players"]:
        data["max_players"] = count
        data["initial_hand_size"] = min(data["initial_hand_size"], data["deck_size"] // count)
    module, names = HOOK_MODULES[game]
    old = {key: value for key, value in data.items() if key != "rules"}
    old["hooks"] = {name: f"{module}:{name}" for name in names}
    return GameConfig.from_dict(old), GameConfig.from_dict(data)


def view(state) -> dict:
    """Everything both rule paths must agree on."""
    seated = [p.player_id for p in state.players]
    passed = state.custom_state.get("passed_player_ids", ())
    return {
        "phase": state.phase,
        "hands": [(p.player_id, p.hand.cards) for p in state.players],
        "table": state.table.cards,
        "deck": state.deck.cards,
        "next_player": state.active_player_id,
        "passed": sorted(i for i in passed if i in seated),
        "winner": state.winner_id,
        "end_reason": state.end_reason,
        "turn_number": state.turn_number,
        "last_action": state.last_action,
        "legal": state.available_actions,
    }


def holder(state) -> str | None:
    return state.custom_state.get("last_play_player_id")


def attempts(state) -> list[GameAction]:
    """Every one-card play and a pass for the active player, plus bad moves."""
    me = next(p for p in state.players if p.player_id == state.active_player_id)
    ids = [c.card_id for c in me.hand.cards]
    other = next(p.player_id for p in state.players if p.player_id != me.player_id)
    return [
        *(GameAction(me.player_id, "play", {"card_ids": [i]}) for i in ids),
        GameAction(me.player_id, "pass", {}),
        GameAction(me.player_id, "play", {"card_ids": ids[:2]}),
        GameAction(me.player_id, "play", {"card_ids": []}),
        GameAction(me.player_id, "play", {"card_ids": ["no-such-card"]}),
        GameAction(me.player_id, "draw", {}),
        GameAction(other, "pass", {}),
    ]


def outcome(state, action, runner):
    try:
        return view(rules.handle_action(state, action, runner)), None
    except EngineError as error:
        return None, type(error)


def compare_game(game: str, count: int, seed: int, leave_chance: float = 0.03) -> int:
    """Play one random game on both paths. Return the number of moves."""
    old_config, new_config = configs(game, seed, count)
    hooks, interpreter = load_hooks(old_config), RuleInterpreter(new_config)
    old, new = EngineAdapter(old_config), EngineAdapter(new_config)
    seats = [(f"p{i}", f"User{i}") for i in range(1, count + 1)]
    old.start_game(seats)
    new.start_game(seats)
    chooser = random.Random(seed)
    for move in range(2000):
        before, after = old.get_state(), new.get_state()
        context = f"{game}, {count} players, seed {seed}, move {move}"
        assert view(before) == view(after), context
        assert holder(before) == after.vars.get("round_holder"), context
        if before.phase is GamePhase.FINISHED:
            return move
        if chooser.random() < leave_chance:
            leaver = chooser.choice(before.players).player_id
            first, second = old.remove_player(leaver), new.remove_player(leaver)
            assert (first.game_over, first.winner_id, first.reason) == (
                second.game_over,
                second.winner_id,
                second.reason,
            ), context
            continue
        legal = []
        for action in attempts(before):
            result = outcome(before, action, hooks)
            assert result == outcome(after, action, interpreter), f"{context}: {action}"
            if result[1] is None:
                legal.append(action)
        action = chooser.choice(legal)
        old.handle_action(action)
        new.handle_action(action)
    raise AssertionError(f"{game}, {count} players, seed {seed}: no end")


@pytest.mark.parametrize("game", ["president", "sample"])
@pytest.mark.parametrize("count", [2, 3, 4, 5, 6])
def test_json_rules_play_like_the_python_rules(game: str, count: int) -> None:
    for seed in range(3):
        compare_game(game, count, seed)

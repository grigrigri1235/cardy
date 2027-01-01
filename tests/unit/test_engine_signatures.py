"""Pin the agreed Day-1 engine function signatures (cardy.engine.setup / rules).

These tests check names and parameters only, so they stay valid after the
stub bodies are replaced by real code.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest

from cardy.engine import rules, setup


@pytest.mark.parametrize(
    "func,expected_params",
    [
        (setup.create_game, ["config"]),
        (setup.start_game, ["state", "players", "rng", "interpreter"]),
        (rules.play_card, ["state", "player_id", "card_id"]),
        (rules.next_turn, ["state"]),
        (rules.check_end, ["state"]),
        (rules.remove_player, ["state", "player_id", "interpreter", "rng"]),
    ],
)
def test_engine_function_parameters(
    func: Callable[..., Any], expected_params: list[str]
) -> None:
    assert list(inspect.signature(func).parameters) == expected_params


def test_start_game_rng_is_optional() -> None:
    rng_param = inspect.signature(setup.start_game).parameters["rng"]
    assert rng_param.default is None


@pytest.mark.parametrize(
    "func",
    [
        setup.create_game,
        setup.start_game,
        rules.play_card,
        rules.next_turn,
        rules.check_end,
        rules.remove_player,
    ],
)
def test_engine_functions_document_their_contract(func: Callable[..., Any]) -> None:
    assert func.__doc__ and len(func.__doc__.strip()) > 40

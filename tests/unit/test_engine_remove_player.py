"""A player leaves a game that runs on the rule path (#133)."""

from __future__ import annotations

import random
import re

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase, PendingChoice
from cardy.contracts.errors import InvalidConfigError
from cardy.engine import rules
from cardy.engine.adapter import EngineAdapter, make_engine
from cardy.engine.model import GameState, make_state
from cardy.interpreter.errors import EffectError
from cardy.interpreter.runtime import RuleInterpreter

PLAIN = {"actions": {"wait": {"past_tense": "waited", "effects": []}}}


def _config(rule_set: dict = PLAIN) -> GameConfig:
    return GameConfig(
        deck_size=12,
        initial_hand_size=2,
        min_players=2,
        max_players=4,
        rules=rule_set,
    )


def _state(
    rule_set: dict = PLAIN, seats: int = 4, active: str = "p1", **values: object
) -> GameState:
    players = [(f"p{i}", f"U{i}", [f"c{i}"]) for i in range(1, seats + 1)]
    return make_state(
        config=_config(rule_set), players=players, active_player_id=active, **values
    )


def _remove(state: GameState, player_id: str, **values: object) -> GameState:
    return rules.remove_player(
        state, player_id, RuleInterpreter(state.config), **values
    )


# --- who moves next -------------------------------------------------------------


@pytest.mark.parametrize(
    ("seats", "direction", "leaver", "next_player"),
    [
        (3, 1, "p1", "p2"),
        (3, 1, "p2", "p3"),
        (3, 1, "p3", "p1"),
        (3, -1, "p1", "p3"),
        (3, -1, "p2", "p1"),
        (3, -1, "p3", "p2"),
        (4, 1, "p1", "p2"),
        (4, 1, "p2", "p3"),
        (4, 1, "p3", "p4"),
        (4, 1, "p4", "p1"),
        (4, -1, "p1", "p4"),
        (4, -1, "p2", "p1"),
        (4, -1, "p3", "p2"),
        (4, -1, "p4", "p3"),
    ],
)
def test_the_active_player_leaves(
    seats: int, direction: int, leaver: str, next_player: str
) -> None:
    state = _state(seats=seats, active=leaver, turn_direction=direction, turn_number=3)
    new = _remove(state, leaver)
    assert new.active_player_id == next_player
    assert leaver not in [p.player_id for p in new.players]
    assert (new.turn_number, new.table, new.deck) == (3, state.table, state.deck)
    assert new.public_state["turn_direction"] == direction


@pytest.mark.parametrize("direction", [1, -1])
def test_another_player_leaves_and_the_turn_stays(direction: int) -> None:
    new = _remove(_state(active="p2", turn_direction=direction), "p3")
    assert new.active_player_id == "p2"
    assert [a.action_type for a in new.available_actions] == ["wait"]


def test_the_game_ends_with_one_player_and_then_with_none() -> None:
    state = _remove(_state(seats=2), "p1")
    assert (state.phase, state.winner_id) == (GamePhase.FINISHED, "p2")
    assert (state.end_reason, state.active_player_id) == ("insufficient_players", None)
    alone = _state(seats=1)
    empty = _remove(alone, "p1")
    assert (empty.phase, empty.winner_id, empty.players) == (
        GamePhase.FINISHED,
        None,
        (),
    )


# --- an open choice ---------------------------------------------------------------

CHOICE_RULES = {
    **PLAIN,
    "initial_vars": {"note": None, "seen": None},
    "choices": {
        "shade": {
            "prompt": "Pick one",
            "options": ["red"],
            "on_resolve": [],
            "on_cancel": [
                {"do": "set_var", "name": "note", "value": "player.username"},
                {"do": "set_var", "name": "seen", "value": "active_player_id"},
            ],
        }
    },
}
CHOICE = PendingChoice("shade", "p2", "Pick one")


def test_the_chooser_leaves() -> None:
    state = _state(CHOICE_RULES, active="p2", pending_choice=CHOICE)
    new = _remove(state, "p2")
    assert new.pending_choice is None
    assert dict(new.vars) == {"note": "U2", "seen": "p3"}
    assert new.active_player_id == "p3"
    assert new.available_actions != ()


def test_another_player_leaves_and_the_choice_stays() -> None:
    state = _state(CHOICE_RULES, active="p2", pending_choice=CHOICE)
    new = _remove(state, "p3")
    assert (new.pending_choice, new.active_player_id) == (CHOICE, "p2")
    assert new.vars.get("note") is None
    assert new.available_actions == ()


def test_the_game_ends_when_the_chooser_of_two_leaves() -> None:
    state = _state(CHOICE_RULES, seats=2, active="p2", pending_choice=CHOICE)
    new = _remove(state, "p2")
    assert (new.phase, new.pending_choice) == (GamePhase.FINISHED, None)
    assert new.end_reason == "insufficient_players"


# --- the trigger --------------------------------------------------------------------


def _triggered(*effects: dict) -> dict:
    return {
        **CHOICE_RULES,
        "triggers": {"on_player_removed": list(effects)},
    }


@pytest.mark.parametrize(
    ("direction", "leaver", "effect", "next_player"),
    [
        (1, "p1", {"do": "set_turn", "player": "'p4'"}, "p4"),
        (1, "p1", {"do": "advance_turn"}, "p3"),
        (-1, "p1", {"do": "advance_turn"}, "p3"),
        (1, "p3", {"do": "advance_turn", "steps": 2}, "p4"),
        (1, "p3", {"do": "set_turn", "player": "next_player_id(removed_player_id)"}, "p4"),
    ],
)
def test_the_trigger_moves_the_turn(
    direction: int, leaver: str, effect: dict, next_player: str
) -> None:
    state = _state(_triggered(effect), active="p1", turn_direction=direction)
    assert _remove(state, leaver).active_player_id == next_player


def test_the_trigger_knows_who_left() -> None:
    effect = {"do": "set_var", "name": "note", "value": "removed_player.username"}
    assert _remove(_state(_triggered(effect)), "p3").vars["note"] == "U3"


@pytest.mark.parametrize(
    "effect",
    [{"do": "set_turn", "player": "'p4'"}, {"do": "advance_turn"}],
)
def test_the_trigger_cannot_move_the_turn_past_an_open_choice(effect: dict) -> None:
    state = _state(_triggered(effect), active="p2", pending_choice=CHOICE)
    new = _remove(state, "p3")
    assert (new.active_player_id, new.pending_choice) == ("p2", CHOICE)


def test_the_trigger_moves_the_turn_after_the_chooser_left() -> None:
    effect = {"do": "set_turn", "player": "'p4'"}
    state = _state(_triggered(effect), active="p2", pending_choice=CHOICE)
    assert _remove(state, "p2").active_player_id == "p4"


def test_outside_playing_only_the_player_is_removed() -> None:
    effect = {"do": "set_var", "name": "note", "value": 1}
    state = _state(_triggered(effect), phase=GamePhase.FINISHED)
    new = _remove(state, "p2")
    assert [p.player_id for p in new.players] == ["p1", "p3", "p4"]
    assert new.vars == state.vars
    assert new.public_state == state.public_state


# --- failing rules ------------------------------------------------------------------

_NOTE = {"do": "set_var", "name": "note", "value": "'changed'"}
# The player who left is unknown by now, so tagging them fails.
_TAG_LEAVER = {"do": "add_player_tag", "tag": "x"}


def test_a_failing_on_cancel_is_dropped_and_the_trigger_still_runs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rule_set = _triggered({"do": "set_var", "name": "seen", "value": "vars.note"})
    rule_set["choices"] = {
        "shade": {
            **CHOICE_RULES["choices"]["shade"],
            "on_cancel": [_NOTE, {**_TAG_LEAVER, "player": "player.id"}],
        }
    }
    new = _remove(_state(rule_set, active="p2", pending_choice=CHOICE), "p2")
    assert dict(new.vars) == {"seen": None}  # on_cancel's note is gone
    assert (new.pending_choice, new.active_player_id) == (None, "p3")
    assert "on_cancel" in caplog.text


def test_a_failing_trigger_drops_its_changes_and_its_turn_plan(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rule_set = _triggered(
        _NOTE,
        {"do": "set_turn", "player": "'p4'"},
        {**_TAG_LEAVER, "player": "removed_player_id"},
    )
    new = _remove(_state(rule_set, active="p2", pending_choice=CHOICE), "p2")
    assert dict(new.vars) == {"note": "U2", "seen": "p3"}  # from on_cancel
    assert new.active_player_id == "p3"
    assert "on_player_removed" in caplog.text


class _ShufflesThenFails(RuleInterpreter):
    """Stands for a rule list that uses the rng and then fails."""

    def __init__(self, config: GameConfig, *, fails: bool) -> None:
        super().__init__(config)
        self.fails = fails

    def run(self, effects, state, **kwargs):
        result = super().run(effects, state, **kwargs)
        result.rng.random()
        if self.fails:
            raise EffectError("no")
        return result


@pytest.mark.parametrize("fails", [True, False])
def test_the_rng_advances_only_for_a_list_that_succeeds(fails: bool) -> None:
    state = _state(_triggered(_NOTE))
    rng = random.Random(1)
    before = rng.getstate()
    rules.remove_player(state, "p2", _ShufflesThenFails(state.config, fails=fails), rng)
    assert (rng.getstate() == before) is fails


def test_a_failing_view_does_not_stop_a_removal() -> None:
    values = {"bad": "first(players)", "low": "1 < first(table)", "good": "player_count"}
    view = [{"key": key, "label": key, "value": value} for key, value in values.items()]
    rule_set = {
        "actions": {
            "wait": {"past_tense": "waited", "effects": []},
            "guarded": {
                "validate": [{"when": "1 < top_card", "error_message": "no"}],
                "past_tense": "guarded",
                "effects": [],
            },
        },
        "public_state_view": view,
    }
    new = _remove(_state(rule_set), "p2")
    assert {f["key"]: f["value"] for f in new.public_state["fields"]} == {"bad": None, "low": None, "good": 3}
    assert [a.action_type for a in new.available_actions] == ["wait"]


# --- the adapter and the load check -----------------------------------------------


@pytest.mark.parametrize(
    ("rule_set", "path"),
    [
        ({"actions": {}}, "rules.actions"),
        (
            _triggered({"do": "repeat_turn"}),
            "rules.triggers.on_player_removed[0]",
        ),
        (
            {
                **PLAIN,
                "choices": {
                    "shade": {
                        **CHOICE_RULES["choices"]["shade"],
                        "on_cancel": [{"do": "set_turn", "player": "player.id"}],
                    }
                },
            },
            "rules.choices.shade.on_cancel[0]",
        ),
    ],
)
def test_broken_rules_are_refused_when_the_engine_is_made(
    rule_set: dict, path: str
) -> None:
    for build in (make_engine, EngineAdapter):
        with pytest.raises(InvalidConfigError, match=re.escape(path)):
            build(_config(rule_set))

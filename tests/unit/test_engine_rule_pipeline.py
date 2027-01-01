"""The five-step pipeline that runs every action of a rule file (#133)."""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction, GamePhase, PendingChoice
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    InvalidConfigError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine import rules
from cardy.engine.adapter import EngineAdapter
from cardy.engine.model import GameState, make_state
from cardy.engine.setup import create_game, start_game
from cardy.interpreter.errors import EffectError, ExpressionEvalError
from cardy.interpreter.runtime import RuleInterpreter

RULES = {
    "vars": {"holder": None},
    "turn": {"skip_tagged": "out"},
    "actions": {
        "play": {
            "label": "Play",
            "min_cards": 1,
            "max_cards": 2,
            "guards": [
                {
                    "check": "card.card_id != 'a1'",
                    "error": "INVALID_CARD",
                    "message": "not that one",
                }
            ],
            "effects": [
                {"do": "move_cards"},
                {"do": "set_var", "name": "holder", "value": "player_id"},
            ],
        },
        "sit_out": {
            "label": "Sit out",
            "effects": [{"do": "add_player_tag", "player": "player_id", "tag": "out"}],
        },
        "again": {"counts_as_turn": False, "effects": [{"do": "repeat_turn"}]},
        "give": {
            "params_schema": {"to": {"type": "string"}},
            "guards": [{"check": "params.to != player_id", "message": "not you"}],
            "effects": [{"do": "set_turn", "player": "params.to"}],
        },
        "jump": {"effects": [{"do": "advance_turn", "count": 2}]},
    },
    "choices": {
        "shade": {
            "prompt": "Pick one",
            "options": [{"value": "red", "label": "Red"}],
            "effects": [{"do": "set_var", "name": "holder", "value": "option"}],
        }
    },
    "public_state_view": {"holder": "vars.holder", "top": "top_card.card_id"},
}
SEATS = [("p1", "A", ["a1", "a2"]), ("p2", "B", ["b1", "b2"]), ("p3", "C", ["c1"])]
CHOICE = PendingChoice("shade", "p1", "Pick one")


def _config(rule_set: dict = RULES, **values: object) -> GameConfig:
    base = {"deck_size": 12, "initial_hand_size": 2, "min_players": 2, "max_players": 4}
    return GameConfig(**{**base, **values}, rules=rule_set)


def _state(rule_set: dict = RULES, **values: object) -> GameState:
    return make_state(config=_config(rule_set), **{"players": SEATS, **values})


def _act(
    state: GameState,
    action_type: str,
    player_id: str | None = None,
    **payload: object,
) -> GameState:
    who = player_id or state.active_player_id
    return rules.handle_action(state, GameAction(who, action_type, payload))


class _AsksChoice(RuleInterpreter):
    """Stands for a block that asks the acting player for a choice."""

    def run(self, effects, state, **kwargs):
        result = super().run(effects, state, **kwargs)
        return replace(result, state=replace(result.state, pending_choice=CHOICE))


class _UsesRng(RuleInterpreter):
    """Stands for a block that shuffles."""

    def run(self, effects, state, **kwargs):
        result = super().run(effects, state, **kwargs)
        result.rng.random()
        return result


# --- 1 and 2: guards and dispatch ----------------------------------------------


@pytest.mark.parametrize(
    ("player_id", "action_type", "payload", "error"),
    [
        ("ghost", "sit_out", {}, PlayerNotFoundError),
        ("p2", "sit_out", {}, OutOfTurnError),
        ("p1", "choose", {"choice_id": "shade", "value": "red"}, InvalidActionError),
        ("p1", "dance", {}, InvalidActionError),
        ("p1", "play", {}, InvalidCardError),
        ("p1", "play", {"card_ids": ["b1"]}, InvalidCardError),
        ("p1", "play", {"card_ids": ["a1"]}, InvalidCardError),
        ("p1", "sit_out", {"card_ids": ["a2"]}, InvalidActionError),
        ("p1", "give", {}, InvalidActionError),
        ("p1", "give", {"to": 3}, InvalidActionError),
        ("p1", "give", {"to": "p1"}, InvalidActionError),
    ],
)
def test_a_bad_action_is_rejected(
    player_id: str, action_type: str, payload: dict, error: type[Exception]
) -> None:
    with pytest.raises(error):
        _act(_state(), action_type, player_id, **payload)


def test_no_action_after_the_game() -> None:
    with pytest.raises(InvalidActionError):
        _act(_state(phase=GamePhase.FINISHED), "sit_out", "p1")


# --- 3: effects on a copy --------------------------------------------------------


def test_a_play_runs_the_effects_and_records_the_action() -> None:
    state = _state()
    new = _act(state, "play", card_ids=["a2"])
    assert [c.card_id for c in new.table.cards] == ["a2"]
    assert dict(new.vars) == {"holder": "p1"}
    assert new.last_action.summary == "A: Play"
    assert [c.card_id for c in new.last_action.cards] == ["a2"]
    assert dict(new.last_action.details) == {"card_ids": ("a2",)}
    assert state == _state()


def test_the_rng_advances_only_when_the_action_succeeds() -> None:
    view = {**RULES, "public_state_view": {"bad": "first(table)"}}
    rng = random.Random(1)
    before = rng.getstate()
    state = _state(view)
    action = GameAction("p1", "play", {"card_ids": ["a2"]})
    with pytest.raises(EffectError):  # fails at the last step, after the effects
        rules.handle_action(state, action, _UsesRng(state.config), rng)
    assert rng.getstate() == before
    assert state == _state(view)
    rules.handle_action(_state(), action, _UsesRng(_config()), rng)
    assert rng.getstate() != before


# --- 4: the turn counter and the end of the game --------------------------------


def test_turn_number_counts_only_actions_that_count() -> None:
    assert _act(_state(), "sit_out").turn_number == 1
    assert _act(_state(), "again").turn_number == 0


def test_playing_the_last_card_ends_the_game() -> None:
    state = _state(active_player_id="p3")
    new = rules.handle_action(
        state,
        GameAction("p3", "play", {"card_ids": ["c1"]}),
        _AsksChoice(state.config),
    )
    assert new.phase is GamePhase.FINISHED
    assert (new.winner_id, new.end_reason) == ("p3", "empty_hand")
    assert (new.active_player_id, new.pending_choice) == (None, None)
    assert new.available_actions == ()
    assert new.public_state["fields"]["top"] == "c1"


def test_max_turns_sees_the_action_being_counted() -> None:
    state = make_state(config=_config(max_turns=1), players=SEATS)
    new = _act(state, "sit_out")
    assert (new.phase, new.end_reason) == (GamePhase.FINISHED, "max_turns")
    assert new.winner_id == "p3"


# --- 5: who moves next ------------------------------------------------------------


@pytest.mark.parametrize(
    ("action_type", "payload", "next_player"),
    [
        ("play", {"card_ids": ["a2"]}, "p2"),
        ("again", {}, "p1"),
        ("give", {"to": "p3"}, "p3"),
        ("jump", {}, "p3"),
    ],
)
def test_the_turn_plan_picks_the_next_player(
    action_type: str, payload: dict, next_player: str
) -> None:
    assert _act(_state(), action_type, **payload).active_player_id == next_player


def test_the_turn_follows_the_direction() -> None:
    assert _act(_state(turn_direction=-1), "sit_out").active_player_id == "p3"


def test_tagged_seats_are_skipped() -> None:
    state = _act(_state(), "sit_out")  # p1 is out
    state = _act(state, "play", card_ids=["b1"])
    assert state.active_player_id == "p3"
    state = _act(state, "sit_out")
    assert state.active_player_id == "p2"
    assert state.players[0].tags == ("out",)


def test_a_requested_choice_holds_the_turn_on_the_chooser() -> None:
    state = _state()
    new = rules.handle_action(
        state, GameAction("p1", "sit_out", {}), _AsksChoice(state.config)
    )
    assert new.pending_choice == CHOICE
    assert new.active_player_id == "p1"
    assert new.available_actions == ()


# --- choices ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action_type", "payload"),
    [
        ("sit_out", {}),
        ("choose", {"choice_id": "shade"}),
        ("choose", {"choice_id": "other", "value": "red"}),
        ("choose", {"choice_id": "shade", "value": "blue"}),
        ("choose", {"choice_id": "shade", "value": "red", "more": 1}),
    ],
)
def test_an_open_choice_takes_only_a_good_answer(
    action_type: str, payload: dict
) -> None:
    with pytest.raises(InvalidActionError):
        _act(_state(pending_choice=CHOICE), action_type, **payload)


def test_answering_a_choice_runs_it_and_moves_on_without_counting() -> None:
    new = _act(_state(pending_choice=CHOICE), "choose", choice_id="shade", value="red")
    assert new.pending_choice is None
    assert dict(new.vars) == {"holder": "red"}
    assert new.last_action.summary == "A: Red"
    assert (new.active_player_id, new.turn_number) == ("p2", 0)


# --- offered actions and public state -------------------------------------------


def test_offered_actions_follow_the_guards_of_the_active_player() -> None:
    new = _act(_state(), "play", card_ids=["a2"])
    new = _act(new, "sit_out")  # p2
    new = _act(new, "sit_out")  # p3
    offered = {a.action_type: a for a in new.available_actions}
    assert new.active_player_id == "p1"
    assert list(offered) == ["sit_out", "again", "give", "jump"]  # only a1 is left
    first = _act(_state(), "again").available_actions[0]
    assert (first.action_type, first.playable_card_ids) == ("play", ("a2",))
    assert (first.min_cards, first.max_cards) == (1, 2)


def test_public_state_holds_only_the_computed_fields() -> None:
    new = _act(_state(deck=["d1"]), "play", card_ids=["a2"])
    assert new.public_state["draw_pile_count"] is None
    assert new.public_state["turn_direction"] == 1
    assert dict(new.public_state["fields"]) == {"holder": "p1", "top": "a2"}
    hidden = ("a1", "b1", "b2", "c1", "d1")
    assert not any(card_id in repr(new.public_state) for card_id in hidden)


def test_the_view_cannot_read_a_hand() -> None:
    view = {**RULES, "public_state_view": {"peek": "first(players).hand"}}
    with pytest.raises(ExpressionEvalError):
        _act(_state(view), "sit_out")


def test_the_passed_tag_fills_the_temporary_custom_state() -> None:
    effects = [{"do": "add_player_tag", "player": "player_id", "tag": "passed"}]
    rule_set = {"actions": {"pass": {"effects": effects}}}
    new = _act(_state(rule_set), "pass")
    assert new.custom_state["passed_player_ids"] == ("p1",)


# --- setup ----------------------------------------------------------------------------

SETUP_RULES = {
    **RULES,
    "setup": [
        {"do": "set_turn", "player": "'p2'"},
        {"do": "set_var", "name": "holder", "value": "active_player_id"},
    ],
}
PLAYERS = [("p1", "A"), ("p2", "B")]


def test_setup_picks_the_first_player_and_computes_the_view() -> None:
    state = start_game(create_game(_config(SETUP_RULES)), PLAYERS, random.Random(3))
    assert state.active_player_id == "p2"
    assert state.public_state["fields"]["holder"] == "p1"
    assert state.available_actions[0].action_type == "play"


def test_an_interpreter_that_is_passed_in_wins_over_the_config() -> None:
    other = RuleInterpreter(
        _config({"vars": {"extra": 7}, "actions": {"wait": {"effects": []}}})
    )
    state = start_game(create_game(_config()), PLAYERS, interpreter=other)
    assert dict(state.vars) == {"extra": 7}
    assert [a.action_type for a in state.available_actions] == ["wait"]


def test_a_failing_setup_leaves_the_rng_alone() -> None:
    broken = {**RULES, "setup": [{"do": "set_turn", "player": "'ghost'"}]}
    rng = random.Random(3)
    before = rng.getstate()
    with pytest.raises(EffectError):
        start_game(create_game(_config(broken)), PLAYERS, rng)
    assert rng.getstate() == before


# --- adapter and removal ----------------------------------------------------------


def test_the_adapter_keeps_its_state_after_a_rejected_action() -> None:
    adapter = EngineAdapter(_config(shuffle_seed=5))
    before = adapter.start_game(PLAYERS)
    with pytest.raises(InvalidActionError):
        adapter.handle_action(GameAction("p1", "give", {"to": "p1"}))
    assert adapter.get_state() is before
    assert EngineAdapter(_config(shuffle_seed=5)).start_game(PLAYERS) == before


def test_the_adapter_rejects_hooks_together_with_rules() -> None:
    hooks = {"check_end": "tests.doubles.fake_hooks:check_end"}
    with pytest.raises(InvalidConfigError):
        EngineAdapter(_config(hooks=hooks))


def test_a_removal_does_not_fail_because_of_faulty_rules() -> None:
    new = rules.remove_player(_state({"actions": {}}), "p2")
    assert [p.player_id for p in new.players] == ["p1", "p3"]
    assert new.available_actions == ()


# --- last_action only names public cards (#133) --------------------------------


def _playing(*effects: dict) -> dict:
    play = {"min_cards": 0, "max_cards": 2, "effects": list(effects)}
    return {"actions": {"play": play}}


def _recorded(*effects: dict) -> tuple[list[str], dict]:
    new = _act(_state(_playing(*effects)), "play", card_ids=["a2", "a1"])
    with pytest.raises(TypeError):
        new.last_action.details["card_ids"] = ()
    return [c.card_id for c in new.last_action.cards], dict(new.last_action.details)


@pytest.mark.parametrize(
    "effects",
    [
        ({"do": "repeat_turn"},),
        ({"do": "move_cards", "to": "deck"},),
        ({"do": "move_cards"}, {"do": "move_cards", "from": "table", "to": "hand", "player": "'p2'"}),
    ],
)
def test_cards_left_in_a_hand_or_the_deck_are_not_recorded(effects: tuple) -> None:
    assert _recorded(*effects) == ([], {"card_ids": ()})


def test_only_the_hidden_cards_are_left_out() -> None:
    to_deck = {"do": "move_cards", "cards": "[first(cards)]", "to": "deck"}
    rest = {"do": "move_cards", "cards": "without(cards, first(cards))"}
    assert _recorded(to_deck, rest) == (["a1"], {"card_ids": ("a1",)})


def test_cards_cleared_from_the_table_are_still_recorded() -> None:
    effects = ({"do": "move_cards"}, {"do": "clear_pile", "pile": "table"})
    assert _recorded(*effects) == (["a2", "a1"], {"card_ids": ("a2", "a1")})

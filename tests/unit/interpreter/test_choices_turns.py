"""The turn and choice blocks: ``skip_turns``, ``reverse_direction``,
``request_choice`` and ``clear_choice``."""

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import ChoiceOption, PendingChoice
from cardy.contracts.errors import InvalidConfigError
from cardy.engine.model import Card, make_state
from cardy.interpreter import EffectError, RuleInterpreter
from cardy.interpreter.primitives import TurnPlan
from cardy.interpreter.schema import validate_rules

CHOICE = {
    "prompt": "Pick one",
    "options": ["a", "b"],
    "on_resolve": [],
}


def config(**places):
    rules = {
        "turn_order": {"skip_tagged": "out"},
        "actions": {
            "go": {"effects": places.get("actions", []), "past_tense": "went"}
        },
        "choices": {
            "pick": {
                **CHOICE,
                "on_resolve": places.get("choices", []),
                "on_cancel": places.get("on_cancel", []),
            }
        },
        "setup": {"effects": places.get("setup", [])},
        "triggers": {"on_player_removed": places.get("on_player_removed", [])},
    }
    card_display = {"accent_attr": "v", "accent_colors": {"a": "#112233"}}
    return GameConfig(
        deck_size=12, initial_hand_size=2, min_players=2, max_players=4, rules=rules,
        card_display=card_display, deck=[{"v": "1"}] * 12,
    )


def run(*effects, seats=3, plan=TurnPlan("advance", 1, "out"), **fields):
    loaded = config()
    players = [(f"p{i}", f"P{i}", (Card(f"c{i}"),)) for i in range(1, seats + 1)]
    state = make_state(config=loaded, players=players, **fields)
    return RuleInterpreter(loaded).run(
        effects, state, names={"player_id": "p1"}, plan=plan
    )


def do(block, /, **args):
    return {"do": block, **args}


# --- skip_turns ---------------------------------------------------------------


@pytest.mark.parametrize("seats", [2, 3, 4])
@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("args, steps", [({}, 2), ({"count": 2}, 3), ({"count": 9}, 10)])
def test_skip_adds_to_the_steps_of_the_plan(seats, direction, args, steps):
    result = run(do("skip_turns", **args), seats=seats, turn_direction=direction)
    assert result.plan == TurnPlan("advance", steps, "out")
    assert result.state.turn_direction == direction


def test_skips_add_up_and_keep_the_tag_of_the_plan():
    result = run(
        do("advance_turn", steps=2, skip_tagged="gone"),
        do("skip_turns"),
        do("skip_turns", count=2),
    )
    assert result.plan == TurnPlan("advance", 5, "gone")


@pytest.mark.parametrize(
    "first", [do("repeat_turn"), do("set_turn", player="'p2'")]
)
def test_skip_replaces_a_plan_that_is_not_advance(first):
    result = run(first, do("skip_turns", count=2))
    assert result.plan == TurnPlan("advance", 3, "out")


def test_a_later_turn_block_replaces_the_skip():
    assert run(do("skip_turns"), do("repeat_turn")).plan == TurnPlan("repeat")


def test_skip_without_a_plan_starts_from_the_default_one():
    assert run(do("skip_turns"), plan=None).plan == TurnPlan("advance", 2, "out")


@pytest.mark.parametrize("count", [0, -1, "vars.nothing ?? null", "'2'"])
def test_skip_count_must_be_a_positive_int(count):
    with pytest.raises(EffectError):
        run(do("skip_turns", count=count))


# --- reverse_direction --------------------------------------------------------


@pytest.mark.parametrize("seats", [2, 3, 4])
@pytest.mark.parametrize("direction", [1, -1])
def test_reverse_changes_the_sign_and_leaves_the_plan(seats, direction):
    result = run(do("reverse_direction"), seats=seats, turn_direction=direction)
    assert result.state.turn_direction == -direction
    assert result.plan == TurnPlan("advance", 1, "out")


def test_two_reverses_cancel_out_and_later_blocks_see_the_new_direction():
    twice = run(do("reverse_direction"), do("reverse_direction"))
    assert twice.state.turn_direction == 1
    seen = run(do("reverse_direction"), do("set_turn", player="next_player_id('p1')"))
    assert seen.plan.target == "p3"


# --- request_choice and clear_choice ------------------------------------------


def test_request_opens_the_choice_for_the_acting_player():
    result = run(do("request_choice", choice_id="pick"))
    assert result.state.pending_choice == PendingChoice(
        "pick",
        "p1",
        "Pick one",
        (ChoiceOption("a", "a", "#112233"), ChoiceOption("b", "b")),
    )
    assert result.plan == TurnPlan("advance", 1, "out")


def test_request_can_name_another_player():
    result = run(do("request_choice", choice_id="pick", player="'p3'"))
    assert result.state.pending_choice.player_id == "p3"


@pytest.mark.parametrize(
    "effect",
    [
        do("request_choice", choice_id="pick", player="'p9'"),
        do("request_choice", choice_id="pick", player=None),
        do("request_choice", choice_id="other"),
    ],
)
def test_request_for_an_unknown_player_or_choice_fails(effect):
    with pytest.raises(EffectError):
        run(effect)


def test_a_second_request_in_one_run_fails():
    request = do("request_choice", choice_id="pick")
    with pytest.raises(EffectError):
        run(request, request)


def test_clear_drops_the_requested_choice():
    result = run(do("request_choice", choice_id="pick"), do("clear_choice"))
    assert result.state.pending_choice is None
    assert result.plan == TurnPlan("advance", 1, "out")


def test_clear_drops_an_open_choice_and_is_fine_without_one():
    opened = PendingChoice("pick", "p2", "Pick one")
    assert run(do("clear_choice"), pending_choice=opened).state.pending_choice is None
    assert run(do("clear_choice")).state.pending_choice is None


# --- where each block may be used ---------------------------------------------

BLOCKS = {
    "skip_turns": do("skip_turns"),
    "request_choice": do("request_choice", choice_id="pick"),
    "clear_choice": do("clear_choice"),
    "reverse_direction": do("reverse_direction"),
}
PLACES = ("actions", "choices", "setup", "on_cancel", "on_player_removed")


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("block", BLOCKS)
def test_places(block, place):
    loaded = config(**{place: [BLOCKS[block]]})
    if block == "reverse_direction" or place in ("actions", "choices"):
        validate_rules(loaded)
    else:
        with pytest.raises(InvalidConfigError, match="not allowed"):
            validate_rules(loaded)


@pytest.mark.parametrize(
    "effect, path",
    [
        (do("request_choice", choice_id="other"), "choice_id"),
        (do("request_choice"), "choice_id"),
        (do("skip_turns", count=0), "count"),
        (do("reverse_direction", count=1), "count"),
        (do("clear_choice", player="player.id"), "player"),
    ],
)
def test_bad_arguments_fail_at_load(effect, path):
    with pytest.raises(InvalidConfigError, match=rf"rules\.actions\.go\.effects\[0\]\.{path}"):
        validate_rules(config(actions=[effect]))

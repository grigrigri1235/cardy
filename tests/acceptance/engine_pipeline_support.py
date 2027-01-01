"""A small made-up game for the #133 pipeline tests (no President, no Taki).

New names are imported inside functions so a missing one fails single tests.
"""

from __future__ import annotations

import random
from dataclasses import replace

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameAction
from cardy.engine import rules as engine_rules
from cardy.engine import setup as engine_setup
from cardy.engine.model import Card, Table, with_hand

NAMES = (("p1", "Ann"), ("p2", "Ben"), ("p3", "Cat"), ("p4", "Dan"))
DECK = [
    {"shape": shape, "size": str(size)}
    for shape in ("circle", "square", "star", "wave")
    for size in range(1, 7)
]


PAST_TENSE = {"play": "played a card", "sweep": "swept"}


def _do(do, **args):
    return {"do": do, **args}


def _var(name, value):
    return _do("set_var", name=name, value=value)


def rules_dict(*, trigger=None, on_cancel=None, wave2=False):
    """Rules using Wave 1 primitives only; ``wave2=True`` adds #143/#144 ones."""
    move = _do("move_cards")
    unknown = _do("add_player_tag", player="'nobody'", tag="out")
    actions = {
        "play": {
            "label": "Play a card",
            "min_cards": 1,
            "max_cards": 1,
            "validate": [
                {"when": "card.shape != 'star'", "error_type": "invalid_card", "error_message": "stars stay"},
                {"when": "vars.locked == false", "error_message": "the game is locked"},
            ],
            "effects": [move],
        },
        "pair": {
            "min_cards": 2,
            "max_cards": 2,
            "validate": [{"when": "all_equal(cards, 'shape')", "error_message": "same shape"}],
            "effects": [move],
        },
        "step": {"effects": []},
        "rest": {"counts_as_turn": False, "effects": []},
        "again": {"effects": [_do("repeat_turn")]},
        "jump": {
            "params_schema": {"to": {"type": "string"}},
            "effects": [_do("set_turn", player="params.to")],
        },
        "leap": {
            "params_schema": {
                "count": {"type": "integer", "required": False, "default": 1, "min": 1}
            },
            "effects": [_do("advance_turn", steps="params.count")],
        },
        "mark": {
            "params_schema": {"who": {"type": "string"}},
            "effects": [_do("add_player_tag", player="params.who", tag="out")],
        },
        "pass": {
            "counts_as_turn": False,
            "effects": [_do("add_player_tag", player="player.id", tag="passed")],
        },
        "claim": {"effects": [_var("holder", "player.id")]},
        "lock": {"effects": [_var("locked", True)]},
        "win_and_jump": {
            "min_cards": 1,
            "max_cards": 1,
            "params_schema": {"to": {"type": "string"}},
            "effects": [move, _do("set_turn", player="params.to")],
        },
        "sweep": {
            "min_cards": 1,
            "max_cards": 1,
            "effects": [move, _do("clear_pile", pile="table")],
        },
        "boom": {
            "min_cards": 1,
            "max_cards": 1,
            "effects": [move, _var("holder", "player.id"), unknown],
        },
        "broken": {"validate": [{"when": "vars.word < 1", "error_message": "never"}], "effects": []},
    }
    if wave2:
        actions["turn_back"] = {"effects": [_do("reverse_direction")]}
        actions["ask"] = {
            "min_cards": 1,
            "max_cards": 1,
            "effects": [move, _do("request_choice", choice_id="color")],
        }
        actions["ask_other"] = {
            "params_schema": {"who": {"type": "string"}},
            "effects": [
                _do("request_choice", choice_id="color", player="params.who"),
                _do("repeat_turn"),
            ],
        }
        actions["draw"] = {"effects": [_do("draw_cards", player="player.id")]}
        actions["churn"] = {"effects": [_do("recycle_pile", **{"from": "table", "to": "deck"})]}
        actions["churn_fail"] = {"effects": [_do("recycle_pile", **{"from": "table", "to": "deck"}), unknown]}
    for name, spec in actions.items():
        spec["past_tense"] = PAST_TENSE.get(name, f"did {name}")
    return {
        "initial_vars": {
            "holder": None,
            "locked": False,
            "word": "text",
            "gone": None,
            "picked": None,
            "cancelled_by": None,
            "active_at_cancel": None,
        },
        "turn_order": {"skip_tagged": "out"},
        "actions": actions,
        "choices": {
            "color": {
                "prompt": "Pick a color",
                "options": ["a", "b"],
                "on_resolve": [_var("picked", "choice")],
                "on_cancel": on_cancel
                if on_cancel is not None
                else [
                    _var("picked", "'cancelled'"),
                    _var("cancelled_by", "player.id"),
                    _var("active_at_cancel", "active_player_id"),
                ],
            }
        },
        "triggers": {
            "on_player_removed": trigger
            if trigger is not None
            else [_var("gone", "removed_player_id")]
        },
        "public_state_view": [
            {"key": "holder", "label": "Holder", "value": "player_name(vars.holder)"},
            {"key": "active", "label": "Turn", "value": "active_player_id"},
            {"key": "top", "label": "Top", "value": "top_card.shape"},
        ],
    }


def make_config(*, max_turns=None, **rule_options):
    return GameConfig.from_dict(
        {
            "game_name": "shapes",
            "deck_size": len(DECK),
            "initial_hand_size": 3,
            "min_players": 2,
            "max_players": 4,
            "max_turns": max_turns,
            "deck": DECK,
            "rules": rules_dict(**rule_options),
        }
    )


def fields(state):
    """The public fields of *state* as ``{key: value}``."""
    return {f["key"]: f["value"] for f in state.public_state["fields"]}


def card(card_id, shape="circle", size="1"):
    return Card(card_id, {"shape": shape, "size": size})


def hand_of(pid, *shapes):
    return [card(f"{pid}-{i}", shape) for i, shape in enumerate(shapes, start=1)]


def new_game(players=3, **config_options):
    """Start a game and give every player circle, square, circle (ids p1-1 ...)."""
    from cardy.interpreter.runtime import RuleInterpreter

    config = make_config(**config_options)
    interpreter = RuleInterpreter(config)
    state = engine_setup.start_game(
        engine_setup.create_game(config),
        NAMES[:players],
        random.Random(1),
        interpreter,
    )
    for pid, _ in NAMES[:players]:
        state = with_hand(state, pid, hand_of(pid, "circle", "square", "circle"))
    return state, interpreter


def act(state, interpreter, action_type, player_id=None, rng=None, **payload):
    """Run one action; the active player acts unless *player_id* is given."""
    action = GameAction(player_id or state.active_player_id, action_type, payload)
    return engine_rules.handle_action(state, action, interpreter, rng)


def with_choice(state, chooser):
    """Open the ``color`` choice for *chooser*, as the engine would hold it."""
    from cardy.contracts.engine import ChoiceOption, PendingChoice

    choice = PendingChoice(
        "color",
        chooser,
        "Pick a color",
        (ChoiceOption("a", "a"), ChoiceOption("b", "b")),
    )
    return replace(state, pending_choice=choice, active_player_id=chooser, available_actions=())


def with_table(state, *cards):
    return replace(state, table=Table(cards))


def tags(state):
    return {p.player_id: tuple(p.tags) for p in state.players}


def hand_ids(state, player_id):
    player = next(p for p in state.players if p.player_id == player_id)
    return [c.card_id for c in player.hand.cards]

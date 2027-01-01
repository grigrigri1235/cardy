"""Apply a list of rule effects to a game state.

Nothing passed in is changed. A call that raises leaves the caller's state and
rng as they were.
"""

from __future__ import annotations

import copy
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from cardy.contracts.config import GameConfig
from cardy.engine.model import Card, GameState
from cardy.interpreter.errors import (
    EffectError,
    ExpressionEvalError,
    LimitExceededError,
)
from cardy.interpreter.evaluator import EvalContext, evaluate
from cardy.interpreter.parser import parse
from cardy.interpreter.primitives import (
    DEFAULT_RULESET,
    PRIMITIVE_REGISTRY,
    Argument,
    TurnPlan,
)
from cardy.interpreter.schema import validate_rules

MAX_EFFECT_STEPS = 128


@dataclass(frozen=True)
class EffectRun:
    """The result of ``RuleInterpreter.run``.

    ``plan`` is the last plan a block set, else the plan passed in. ``rng`` is
    a copy of the rng passed in, advanced by the blocks. ``steps`` counts the
    effects executed, including the ``steps`` passed in.
    """

    state: GameState
    plan: TurnPlan | None
    rng: random.Random
    steps: int


class RuleInterpreter:
    """Runs the effects of one game's rules."""

    def __init__(self, config: GameConfig) -> None:
        """Raise ``InvalidConfigError`` if the rules of *config* have a fault."""
        validate_rules(config)
        self.config = config
        self.rules: Mapping[str, object] = (
            DEFAULT_RULESET if config.rules is None else config.rules
        )

    def default_plan(self) -> TurnPlan:
        """The plan an action or a choice starts with."""
        return TurnPlan("advance", 1, self.rules.get("turn_order", {}).get("skip_tagged"))

    def evaluate(
        self,
        expression: object,
        state: GameState,
        *,
        names: Mapping[str, object] | None = None,
        removed_seat: tuple[str, int] | None = None,
        path: str = "",
    ) -> object:
        """Return the value of an expression string against *state*.

        A JSON null, bool or int is its own value. *names* adds the names of
        the place, such as ``cards`` or ``params``. It may also give
        ``player_id``, who acts: rule text cannot use that name, but with a
        seated one ``player`` and ``hand`` come from *state* unless *names*
        gives them.
        """
        if not isinstance(expression, str):
            return expression
        given = {} if names is None else names
        start_vars = self.rules.get("initial_vars", {})
        values = {
            "active_player_id": state.active_player_id,
            "player_count": len(state.players),
            "players": state.players,
            "turn_number": state.turn_number,
            "turn_direction": state.turn_direction,
            "deck_count": len(state.deck.cards),
            "table_count": len(state.table.cards),
            "table": state.table.cards,
            "top_card": state.table.top_card,
            "vars": {**start_vars, **state.vars},
        }
        for player in state.players:
            if player.player_id == given.get("player_id"):
                values["player"] = player
                values["hand"] = player.hand.cards
        values.update(given)
        values.pop("player_id", None)
        context = EvalContext(
            values,
            players=state.players,
            turn_direction=state.turn_direction,
            orderings=self.rules.get("orderings", {}),
            removed_seat=removed_seat,
        )
        return evaluate(parse(expression, path=path), context, path=path)

    def run(
        self,
        effects: Sequence[Mapping[str, object]],
        state: GameState,
        *,
        names: Mapping[str, object] | None = None,
        rng: random.Random | None = None,
        plan: TurnPlan | None = None,
        steps: int = 0,
        removed_seat: tuple[str, int] | None = None,
        path: str = "",
    ) -> EffectRun:
        """Run *effects* in order, each seeing the result of the ones before.

        Pass the ``rng`` and ``steps`` of one result to the next call to share
        them between the lists of one engine call.
        """
        block_run = BlockRun(
            self,
            state,
            names={} if names is None else names,
            rng=random.Random() if rng is None else copy.deepcopy(rng),
            plan=plan,
            steps=steps,
            removed_seat=removed_seat,
        )
        block_run.run_all(effects, path)
        return EffectRun(block_run.state, block_run.plan, block_run.rng, block_run.steps)


class BlockRun:
    """The working values of one ``run``, as the blocks see them."""

    def __init__(
        self,
        interpreter: RuleInterpreter,
        state: GameState,
        *,
        names: Mapping[str, object],
        rng: random.Random,
        plan: TurnPlan | None,
        steps: int,
        removed_seat: tuple[str, int] | None,
    ) -> None:
        self.rules = interpreter.rules
        self.config = interpreter.config
        self.state = state
        self.rng = rng
        self.plan = plan
        self.steps = steps
        self._interpreter = interpreter
        self._names = names
        self._removed_seat = removed_seat
        self._effect: Mapping[str, object] = {}
        self._arguments: Mapping[str, Argument] = {}
        self._path = ""

    def run_all(self, effects: Sequence[Mapping[str, object]], path: str) -> None:
        for index, effect in enumerate(effects):
            self._run_one(effect, f"{path}[{index}]")

    def _run_one(self, effect: Mapping[str, object], path: str) -> None:
        self.steps += 1
        if self.steps > MAX_EFFECT_STEPS:
            raise LimitExceededError(
                f"more than {MAX_EFFECT_STEPS} effects executed", path=path
            )
        self._effect, self._path = effect, path
        if "do" not in effect and "if" in effect:
            self._run_if(effect, path)
            return
        name = effect.get("do")
        block = PRIMITIVE_REGISTRY.get(name) if isinstance(name, str) else None
        if block is None:
            raise EffectError(f"unknown primitive {name!r}", path=path)
        # Beside "do", a false "if" skips the block and leaves its arguments unread.
        if "if" in effect and not self._condition(effect, path):
            return
        self._arguments = block.arguments
        block.run(self)

    def _condition(self, effect: Mapping[str, object], path: str) -> bool:
        condition = self._evaluate(effect["if"], f"{path}.if")
        if not isinstance(condition, bool):
            raise ExpressionEvalError("'if' needs true or false", path=f"{path}.if")
        return condition

    def _run_if(self, effect: Mapping[str, object], path: str) -> None:
        branch = "then" if self._condition(effect, path) else "else"
        self.run_all(effect.get(branch, ()), f"{path}.{branch}")

    def _evaluate(self, expression: object, path: str) -> object:
        return self._interpreter.evaluate(
            expression,
            self.state,
            names=self._names,
            removed_seat=self._removed_seat,
            path=path,
        )

    # What a block reads and changes

    def fail(self, message: str, argument: str) -> EffectError:
        return EffectError(message, path=f"{self._path}.{argument}")

    def given(self, argument: str) -> bool:
        return self._effect.get(argument) is not None

    def _raw(self, argument: str) -> object:
        if argument in self._effect:
            return self._effect[argument]
        described = self._arguments[argument]
        if described.required:
            raise self.fail("missing argument", argument)
        return described.default

    def value(self, argument: str) -> object:
        """The value of an ``expr`` argument."""
        return self._evaluate(self._raw(argument), f"{self._path}.{argument}")

    def name(self, argument: str) -> str:
        """The string of a ``name`` argument."""
        raw = self._raw(argument)
        choices = self._arguments[argument].choices
        if not isinstance(raw, str) or (choices and raw not in choices):
            raise self.fail(f"bad name {raw!r}", argument)
        return raw

    def flag(self, argument: str) -> bool:
        """The bool of a ``bool`` argument."""
        raw = self._raw(argument)
        if not isinstance(raw, bool):
            raise self.fail("needs true or false", argument)
        return raw

    def passes(self, argument: str, card: Card) -> bool:
        """An ``expr`` argument that tests *card*, known to it as ``card``."""
        path = f"{self._path}.{argument}"
        result = self._interpreter.evaluate(
            self._raw(argument),
            self.state,
            names={**self._names, "card": card},
            removed_seat=self._removed_seat,
            path=path,
        )
        if not isinstance(result, bool):
            raise ExpressionEvalError(f"'{argument}' needs true or false", path=path)
        return result

    def player_index(self) -> int:
        """The seat of the ``player`` argument."""
        player_id = self.value("player")
        for index, player in enumerate(self.state.players):
            if player.player_id == player_id:
                return index
        raise self.fail("unknown player", "player")

    def set_player(self, index: int, **changes: object) -> None:
        players = list(self.state.players)
        players[index] = replace(players[index], **changes)
        self.state = replace(self.state, players=tuple(players))


__all__ = ["MAX_EFFECT_STEPS", "EffectRun", "RuleInterpreter"]

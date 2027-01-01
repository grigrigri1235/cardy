"""Turns, playing, passing, end conditions and player removal (owner: Itamar, #11 + #15).

All functions are pure: they never mutate *state*, they return a new
``GameState``, and they raise before producing anything.

Every action runs through one pipeline, ``handle_action``, driven by the
``rules`` of the game config: (1) checks of phase and player, (2) dispatch,
(3) effects on a copy of the rng, (4) ``turn_number`` and ``check_end``, (5) an open choice or the
turn plan, then ``public_state`` and ``available_actions``.

End reasons written to ``GameState.end_reason``:

- ``"empty_hand"``: a player played their last card and wins.
- ``"insufficient_players"``: fewer than 2 players are left.
- ``"max_turns"``: ``config.max_turns`` cards were played without a winner.

(The reason ``"player_disconnected"`` is not an end reason. The adapter
reports it for a removal that does not end the game.)
"""

from __future__ import annotations

import logging
import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from types import MappingProxyType

from cardy.contracts.engine import (
    ACTION_CHOOSE,
    AvailableAction,
    GameAction,
    GamePhase,
    LastAction,
)
from cardy.contracts.errors import (
    InvalidActionError,
    InvalidCardError,
    InvalidConfigError,
    OutOfTurnError,
    PlayerNotFoundError,
)
from cardy.engine.model import Card, GameState, Hand, Player, Table
from cardy.interpreter.errors import (
    EffectError,
    ExpressionEvalError,
    InterpreterError,
)
from cardy.interpreter.primitives import TurnPlan
from cardy.interpreter.runtime import EffectRun, RuleInterpreter

_log = logging.getLogger(__name__)


def move_cards_to_table(
    state: GameState, player_id: str, card_ids: Sequence[str]
) -> GameState:
    """Move the cards *card_ids* from *player_id*'s hand onto the table.

    The cards land on the table in the given order, so the last id ends up on
    top. Nothing else changes: no turn change, no ``turn_number``, no end
    check. Raises ``PlayerNotFoundError`` for an unknown player and
    ``InvalidCardError`` if a card is not in the hand (or is named twice).
    """
    player_idx = _player_index(state, player_id)
    player = state.players[player_idx]
    remaining = list(player.hand.cards)
    moved: list[Card] = []
    for card_id in card_ids:
        found = next((i for i, c in enumerate(remaining) if c.card_id == card_id), None)
        if found is None:
            raise InvalidCardError(
                f"Card '{card_id}' is not in player '{player_id}'s hand."
            )
        moved.append(remaining.pop(found))
    new_players = (
        state.players[:player_idx]
        + (replace(player, hand=Hand(tuple(remaining))),)
        + state.players[player_idx + 1 :]
    )
    return replace(
        state,
        players=new_players,
        table=Table(state.table.cards + tuple(moved)),
    )


def _player_index(state: GameState, player_id: str) -> int:
    for idx, candidate in enumerate(state.players):
        if candidate.player_id == player_id:
            return idx
    raise PlayerNotFoundError(f"Unknown player_id '{player_id}'.")


def play_card(state: GameState, player_id: str, card_id: str) -> GameState:
    """Play *card_id* from *player_id*'s hand onto the table.

    Validate in this order and raise the first error that applies:

    1. ``state.phase`` is not ``PLAYING`` -> ``InvalidActionError``
    2. *player_id* is not in ``state.players`` -> ``PlayerNotFoundError``
    3. *player_id* is not ``state.active_player_id`` -> ``OutOfTurnError``
    4. *card_id* is not in that player's hand -> ``InvalidCardError``

    Then the card moves and the rules of the config decide the rest, see
    ``handle_action``. With ``DEFAULT_RULESET`` the card goes on top of the
    table, ``turn_number`` grows by 1, ``check_end`` runs and the turn passes
    to the next seat.
    """
    action = GameAction(player_id, "play", {"card_ids": [card_id]})
    return handle_action(state, action)


def handle_action(
    state: GameState,
    action: GameAction,
    interpreter: RuleInterpreter | None = None,
    rng: random.Random | None = None,
) -> GameState:
    """Run *action* through the five steps and return the new state.

    ``interpreter=None`` means ``RuleInterpreter(state.config)``. *rng* advances
    only when the call succeeds. *state* is never changed.
    """
    if interpreter is None:
        interpreter = RuleInterpreter(state.config)
    rules = interpreter.rules

    # 1. Checks that hold for every action.
    if state.phase is not GamePhase.PLAYING:
        raise InvalidActionError(
            f"Cannot play card while game is in phase {state.phase.value}."
        )
    player = state.players[_player_index(state, action.player_id)]
    if action.player_id != state.active_player_id:
        raise OutOfTurnError(
            f"It is '{state.active_player_id}'s turn, not '{action.player_id}'s."
        )
    choosing = action.action_type == ACTION_CHOOSE
    if choosing != (state.pending_choice is not None):
        raise InvalidActionError(
            "There is no open choice." if choosing else "A choice must be made first."
        )

    # 2. Dispatch: the open choice, or an action of the rules.
    cards: tuple[Card, ...] = ()
    names: dict[str, object] = {"player_id": action.player_id}
    if choosing:
        choice_id, value = _chosen_option(state, rules, action)
        effects = rules["choices"][choice_id]["on_resolve"]
        path = f"rules.choices.{choice_id}.on_resolve"
        summary = f"chose {value}"
        names["choice"] = value
        counts = False
    else:
        spec = rules["actions"].get(action.action_type)
        if spec is None:
            raise InvalidActionError(f"Unknown action type {action.action_type!r}.")
        cards = _chosen_cards(player, spec, action)
        names.update(_card_names(cards, _params(spec, action)))
        _validate(interpreter, state, action.action_type, spec, names)
        effects = spec["effects"]
        path = f"rules.actions.{action.action_type}.effects"
        summary = spec["past_tense"]
        counts = spec.get("counts_as_turn", True)

    # 3. Run the effects on a copy of the rng.
    result = interpreter.run(
        effects,
        replace(state, pending_choice=None),
        names=names,
        rng=rng,
        plan=interpreter.default_plan(),
        path=path,
    )

    # 4. Count the turn first, so ``max_turns`` sees it, then check the end.
    shown, details = _public_part(result.state, cards, action.payload)
    record = LastAction(
        player.player_id,
        player.username,
        action.action_type,
        shown,
        summary,
        details,
    )
    new = check_end(
        replace(
            result.state,
            last_action=record,
            turn_number=state.turn_number + (1 if counts else 0),
        )
    )

    # 5. An open choice drops the plan. Otherwise the plan moves the turn.
    if new.phase is GamePhase.PLAYING:
        if new.pending_choice is not None:
            active = new.pending_choice.player_id
        else:
            active = _planned_player(new, action.player_id, result.plan)
        new = replace(new, active_player_id=active)
    new = refresh_view(new, interpreter)
    if rng is not None:
        rng.setstate(result.rng.getstate())
    return new


def _public_part(
    state: GameState, cards: tuple[Card, ...], payload: Mapping
) -> tuple[tuple[Card, ...], Mapping]:
    """*cards* and *payload* without the cards now in a hand or in the deck."""
    hidden = {card.card_id for card in state.deck.cards}
    for player in state.players:
        hidden.update(card.card_id for card in player.hand.cards)
    shown = tuple(card for card in cards if card.card_id not in hidden)
    if len(shown) == len(cards):
        return cards, payload
    return shown, {**payload, "card_ids": tuple(card.card_id for card in shown)}


def _chosen_option(
    state: GameState, rules: Mapping, action: GameAction
) -> tuple[str, str]:
    """The open choice and the option that *action* picks."""
    choice_id = state.pending_choice.choice_id
    if set(action.payload) != {"choice_id", "value"}:
        raise InvalidActionError("A choice needs exactly choice_id and value.")
    if action.payload["choice_id"] != choice_id:
        raise InvalidActionError(f"The open choice is '{choice_id}'.")
    for option in rules["choices"][choice_id]["options"]:
        if option == action.payload["value"]:
            return choice_id, option
    raise InvalidActionError("That value is not one of the options.")


def _chosen_cards(
    player: Player, spec: Mapping, action: GameAction
) -> tuple[Card, ...]:
    fewest, most = spec.get("min_cards", 0), spec.get("max_cards", 0)
    if most == 0:
        return ()
    card_ids = action.payload.get("card_ids")
    if not (fewest == 0 and card_ids in (None, ())):
        _check_play_cards(player, action)
    card_ids = card_ids or ()
    if not fewest <= len(card_ids) <= most:
        raise InvalidActionError(
            f"This action takes {fewest} to {most} cards, not {len(card_ids)}."
        )
    by_id = {card.card_id: card for card in player.hand.cards}
    return tuple(by_id[card_id] for card_id in card_ids)


def _params(spec: Mapping, action: GameAction) -> dict[str, object]:
    schema = spec.get("params_schema", {})
    allowed = set(schema)
    if spec.get("max_cards", 0) > 0:
        allowed.add("card_ids")
    for name in action.payload:
        if name not in allowed:
            raise InvalidActionError(f"Unknown parameter {name!r}.")
    params: dict[str, object] = {}
    for name, rule in schema.items():
        if name not in action.payload:
            if rule.get("required", True):
                raise InvalidActionError(f"Parameter '{name}' is missing.")
            params[name] = rule.get("default")
            continue
        value = action.payload[name]
        kind = rule["type"]
        if kind == "string":
            valid = isinstance(value, str)
        elif kind == "boolean":
            valid = isinstance(value, bool)
        elif kind == "integer":
            valid = (
                type(value) is int
                and value >= rule.get("min", value)
                and value <= rule.get("max", value)
            )
        else:
            valid = any(value == o["value"] for o in rule["options"])
        if not valid:
            raise InvalidActionError(f"Parameter '{name}' has a bad value.")
        params[name] = value
    return params


def _card_names(cards: tuple[Card, ...], params: Mapping) -> dict[str, object]:
    return {
        "cards": cards,
        "card": cards[0] if cards else None,
        "params": MappingProxyType(dict(params)),
    }


def _validate(
    interpreter: RuleInterpreter,
    state: GameState,
    action_type: str,
    spec: Mapping,
    names: Mapping[str, object],
) -> None:
    """Raise for the first ``validate`` entry of *spec* that does not hold."""
    for index, entry in enumerate(spec.get("validate", ())):
        path = f"rules.actions.{action_type}.validate[{index}].when"
        passed = interpreter.evaluate(entry["when"], state, names=names, path=path)
        if not isinstance(passed, bool):
            raise ExpressionEvalError("'when' needs true or false", path=path)
        if not passed:
            card_error = entry.get("error_type") == "invalid_card"
            error = InvalidCardError if card_error else InvalidActionError
            raise error(entry["error_message"])


def _planned_player(state: GameState, acting_id: str, plan: TurnPlan) -> str:
    if plan.mode == "repeat":
        return acting_id
    if plan.mode == "set":
        return plan.target
    start, count = _player_index(state, acting_id), len(state.players)
    order = [
        state.players[(start + state.turn_direction * k) % count]
        for k in range(1, count + 1)
    ]
    open_seats = [p for p in order if plan.skip_tagged not in p.tags] or order
    return open_seats[(plan.steps - 1) % len(open_seats)].player_id


# --- the public view of a state -----------------------------------------------

_DRAW_BLOCKS = ("draw_cards", "recycle_pile", "deal_to_pile")


def refresh_view(
    state: GameState, interpreter: RuleInterpreter, *, strict: bool = True
) -> GameState:
    """Return *state* with ``public_state`` and ``available_actions`` computed.

    With ``strict=False`` a ``public_state_view`` field that fails has the
    value ``None`` instead of raising.
    """
    return replace(
        state,
        public_state=_public_state(state, interpreter, strict),
        available_actions=_available_actions(state, interpreter),
    )


def _mentions(node: object, keys: tuple[str, ...], values: tuple[str, ...]) -> bool:
    if isinstance(node, Mapping):
        return any(
            (key in keys and isinstance(item, str) and item in values)
            or _mentions(item, keys, values)
            for key, item in node.items()
        )
    if isinstance(node, (list, tuple)):
        return any(_mentions(item, keys, values) for item in node)
    return False


def _public_state(
    state: GameState, interpreter: RuleInterpreter, strict: bool
) -> dict:
    fields = []
    for index, entry in enumerate(interpreter.rules.get("public_state_view", ())):
        path = f"rules.public_state_view[{index}].value"
        try:
            # No acting player is named, so no hand can be read.
            value = interpreter.evaluate(entry["value"], state, path=path)
            if value is not None and not isinstance(value, (bool, int, str)):
                raise EffectError("needs null, a bool, an int or a string", path=path)
        except InterpreterError as error:
            if strict:
                raise
            _log.warning("Public field left empty: %s", error)
            value = None
        fields.append({"key": entry["key"], "label": entry["label"], "value": value})
    draws = _mentions(interpreter.rules, ("do",), _DRAW_BLOCKS)
    return {
        "draw_pile_count": len(state.deck.cards) if draws else None,
        "turn_direction": state.turn_direction,
        "fields": fields,
    }


def _available_actions(
    state: GameState, interpreter: RuleInterpreter
) -> tuple[AvailableAction, ...]:
    if (
        state.phase is not GamePhase.PLAYING
        or state.pending_choice is not None
        or state.active_player_id is None
    ):
        return ()
    player = state.players[_player_index(state, state.active_player_id)]
    hand = player.hand.cards
    found = []
    for action_type, spec in interpreter.rules["actions"].items():
        fewest, most = spec.get("min_cards", 0), spec.get("max_cards", 0)
        schema = spec.get("params_schema", {})
        needs_input = any(p.get("required", True) for p in schema.values())
        defaults = {name: p.get("default") for name, p in schema.items()}

        def allows(cards: tuple[Card, ...]) -> bool:
            names = {"player_id": player.player_id, **_card_names(cards, defaults)}
            try:
                _validate(interpreter, state, action_type, spec, names)
            except (InterpreterError, InvalidActionError, InvalidCardError):
                return False
            return True

        playable: tuple[str, ...] = ()
        if most == 0:
            if not needs_input and not allows(()):
                continue
        else:
            if len(hand) < fewest:
                continue
            any_card = needs_input or fewest > 1
            playable = tuple(c.card_id for c in hand if any_card or allows((c,)))
            if not playable:
                continue
        kind = spec.get("kind", "card_selection" if most > 0 else "simple")
        style = spec.get(
            "style", "primary" if kind == "card_selection" else "secondary"
        )
        label = spec.get("label", _default_label(action_type, kind, most))
        found.append(
            AvailableAction(
                action_type, label, playable, fewest, most, schema, kind, style
            )
        )
    return tuple(found)


def _default_label(action_type: str, kind: str, most: int) -> str:
    """The button text of an action that has no ``label``."""
    words = [word[0].upper() + word[1:] for word in action_type.split("_") if word]
    if kind == "card_selection":
        words.append("Cards" if most > 1 else "Card")
    return " ".join(words) or action_type


def _check_play_cards(player: Player, action: GameAction) -> None:
    card_ids = action.payload.get("card_ids")
    if not isinstance(card_ids, tuple) or not card_ids:
        raise InvalidCardError("A play needs a non-empty list of card_ids.")
    if not all(isinstance(c, str) and c for c in card_ids):
        raise InvalidCardError("card_ids must be non-empty strings.")
    if len(set(card_ids)) != len(card_ids):
        raise InvalidCardError("card_ids must not repeat a card.")
    held = {card.card_id for card in player.hand.cards}
    for card_id in card_ids:
        if card_id not in held:
            raise InvalidCardError(
                f"Card '{card_id}' is not in player '{player.player_id}'s hand."
            )


def next_turn(state: GameState) -> GameState:
    """Pass the turn to the next player in seating order.

    The next player is the one after ``state.active_player_id`` in
    ``state.players``, wrapping from the last player back to the first. Only
    ``active_player_id`` changes; ``turn_number`` is counted by ``play_card``.

    Raises ``InvalidActionError`` when ``state.phase`` is not ``PLAYING``.
    """
    if state.phase is not GamePhase.PLAYING:
        raise InvalidActionError(
            f"Cannot advance turn while game is in phase {state.phase.value}."
        )
    if not state.players:
        raise InvalidActionError("Cannot advance turn with no players in the game.")
    if state.active_player_id is None:
        raise InvalidActionError(
            "Cannot advance turn when active_player_id is None."
        )

    active_idx: int | None = None
    for idx, player in enumerate(state.players):
        if player.player_id == state.active_player_id:
            active_idx = idx
            break
    if active_idx is None:
        raise InvalidActionError(
            f"Active player '{state.active_player_id}' is not in players."
        )

    next_idx = (active_idx + 1) % len(state.players)
    return replace(state, active_player_id=state.players[next_idx].player_id)


def check_end(state: GameState) -> GameState:
    """Return *state* finished if an end condition holds, else *state* unchanged.

    Never raises. If ``state.phase`` is not ``PLAYING``, return *state* as is.
    Otherwise test these conditions in order and apply the first that holds:

    1. Fewer than 2 players are left -> ``end_reason = "insufficient_players"``;
       ``winner_id`` = the one remaining player's id, or ``None`` if nobody
       is left.
    2. A player has an empty hand -> ``end_reason = "empty_hand"``;
       ``winner_id`` = that player's id (the first in seating order if there
       are several).
    3. ``config.max_turns`` is not ``None`` and ``turn_number >= max_turns``
       -> ``end_reason = "max_turns"``; ``winner_id`` = the player holding the
       fewest cards, or ``None`` (a draw) if two or more players tie for the
       fewest. This rule is a Day-1 default; Itamar may change it before
       implementing it, and must then update this docstring.

    A finished state always has ``phase = FINISHED`` and
    ``active_player_id = None``, and keeps all current players (including the
    winner) in ``players``.

    ``config.end_condition`` is always ``"empty_hand"`` today, which is rule 2.
    """
    if state.phase is not GamePhase.PLAYING:
        return state

    def finished(winner_id: str | None, reason: str) -> GameState:
        return replace(
            state,
            phase=GamePhase.FINISHED,
            winner_id=winner_id,
            end_reason=reason,
            active_player_id=None,
            pending_choice=None,
            available_actions=(),
        )

    if len(state.players) < 2:
        winner_id = state.players[0].player_id if state.players else None
        return finished(winner_id, "insufficient_players")

    for player in state.players:
        if len(player.hand) == 0:
            return finished(player.player_id, "empty_hand")

    if (
        state.config.max_turns is not None
        and state.turn_number >= state.config.max_turns
    ):
        min_cards = min(len(player.hand) for player in state.players)
        leaders = tuple(
            player.player_id
            for player in state.players
            if len(player.hand) == min_cards
        )
        winner_id = leaders[0] if len(leaders) == 1 else None
        return finished(winner_id, "max_turns")

    return state


def remove_player(
    state: GameState,
    player_id: str,
    interpreter: RuleInterpreter | None = None,
    rng: random.Random | None = None,
) -> GameState:
    """Remove *player_id* from the game (called when a player disconnects).

    Raises ``PlayerNotFoundError`` if *player_id* is not in ``state.players``.
    It must not raise for a player who is in the game, in any phase.

    The player and their hand leave the game; their cards do not go back to
    the deck or onto the table. The seating order of the others is kept, and
    ``turn_number`` does not change. In a phase other than ``PLAYING`` nothing
    else changes.

    While ``PLAYING``, in this order:

    1. ``last_action`` is cleared if the removed player made it.
    2. If they were the active player, the turn goes to the next seat along
       ``turn_direction``, as it was before any rule of this removal.
    3. If they had to answer the open choice, it closes and its ``on_cancel``
       runs.
    4. ``triggers.on_player_removed`` runs. A turn plan it sets is applied,
       unless another player's choice is open.
    5. ``check_end``, then ``public_state`` and ``available_actions``.

    A rule list that fails is logged and its changes are dropped. The removal
    goes on. ``interpreter=None`` means ``RuleInterpreter(state.config)``.
    *rng* advances only when the new state is returned.
    """
    seat = _player_index(state, player_id)
    leaver = state.players[seat]
    players = state.players[:seat] + state.players[seat + 1 :]
    if state.phase is not GamePhase.PLAYING:
        return replace(state, players=players)
    if interpreter is None:
        try:
            interpreter = RuleInterpreter(state.config)
        except InvalidConfigError as error:
            # A removal must never fail because of rules.
            _log.warning("Removing '%s' without rules: %s", player_id, error)
    rule_set = {} if interpreter is None else interpreter.rules

    last_action = state.last_action
    if last_action is not None and last_action.player_id == player_id:
        # The record names a player who left the game, so drop it.
        last_action = None
    active = state.active_player_id
    if active == player_id:
        after_gap = seat if state.turn_direction >= 0 else seat - 1
        active = players[after_gap % len(players)].player_id if players else None
    run = EffectRun(
        replace(
            state,
            players=players,
            last_action=last_action,
            active_player_id=active,
        ),
        None,
        random.Random() if rng is None else rng,
        0,
    )
    gap = (player_id, seat)

    choice = state.pending_choice
    if choice is not None and choice.player_id == player_id:
        run = replace(run, state=replace(run.state, pending_choice=None))
        run = _run_removal_rules(
            interpreter,
            rule_set.get("choices", {}).get(choice.choice_id, {}).get("on_cancel"),
            run,
            names={"player_id": player_id, "player": leaver},
            removed_seat=gap,
            path=f"rules.choices.{choice.choice_id}.on_cancel",
        )

    run = _run_removal_rules(
        interpreter,
        rule_set.get("triggers", {}).get("on_player_removed"),
        run,
        names={"removed_player_id": player_id, "removed_player": leaver},
        removed_seat=gap,
        path="rules.triggers.on_player_removed",
    )
    new = run.state
    if (
        run.plan is not None
        and new.pending_choice is None
        and new.active_player_id is not None
    ):
        active = _planned_player(new, new.active_player_id, run.plan)
        new = replace(new, active_player_id=active)

    new = check_end(new)
    if interpreter is None:
        new = replace(new, available_actions=())
    else:
        new = refresh_view(new, interpreter, strict=False)
    if rng is not None:
        rng.setstate(run.rng.getstate())
    return new


def _run_removal_rules(
    interpreter: RuleInterpreter | None,
    effects: Sequence[Mapping[str, object]] | None,
    run: EffectRun,
    *,
    names: Mapping[str, object],
    removed_seat: tuple[str, int],
    path: str,
) -> EffectRun:
    """Run one rule list of a removal. If it fails, return *run* as it was."""
    if not effects:
        return run
    try:
        return interpreter.run(
            effects,
            run.state,
            names=names,
            rng=run.rng,
            steps=run.steps,
            removed_seat=removed_seat,
            path=path,
        )
    except InterpreterError as error:
        _log.warning("Dropped %s during a removal: %s", path, error)
        return run


__all__ = [
    "check_end",
    "handle_action",
    "move_cards_to_table",
    "next_turn",
    "play_card",
    "refresh_view",
    "remove_player",
]

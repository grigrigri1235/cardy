"""Check the ``rules`` of a game config when the game is loaded.

A mistake in a rule file is reported here, with its JSON path, so that it
never shows up in the middle of a game. What each block takes and where it is
allowed comes from ``PRIMITIVE_REGISTRY``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from cardy.contracts.config import GameConfig
from cardy.contracts.errors import InvalidConfigError
from cardy.interpreter.ast_nodes import (
    Attribute,
    BoolOp,
    Call,
    Coalesce,
    Compare,
    ListLiteral,
    Literal,
    Name,
    Node,
    Not,
)
from cardy.interpreter.errors import ExpressionEvalError, InterpreterError
from cardy.interpreter.parser import parse
from cardy.interpreter.primitives import PRIMITIVE_REGISTRY, Argument
from cardy.interpreter.queries import QUERY_FUNCTIONS
from cardy.interpreter.tokens import KEYWORDS

# The type of each plain name. "or null" is left out: such a value passes
# where the type fits.
_STATE_NAMES = {
    "active_player_id": "string",
    "player_count": "int",
    "players": "list",
    "turn_number": "int",
    "turn_direction": "int",
    "deck_count": "int",
    "table_count": "int",
    "table": "list",
    "top_card": "card",
    "vars": "mapping",
}
_CHOOSER = {"player": "player"}
# The plain names of each place that runs effects or expressions.
_PLACE_NAMES = {
    "actions": {
        **_STATE_NAMES,
        **_CHOOSER,
        "hand": "list",
        "cards": "list",
        "card": "card",
        "params": "mapping",
    },
    "choices": {**_STATE_NAMES, **_CHOOSER, "hand": "list", "choice": "string"},
    "on_cancel": {**_STATE_NAMES, **_CHOOSER},
    "on_player_removed": {
        **_STATE_NAMES,
        "removed_player_id": "string",
        "removed_player": "player",
    },
    "setup": _STATE_NAMES,
    "public_state_view": _STATE_NAMES,
}

# The result type of each query; ``first`` and ``last`` can give anything.
_QUERY_TYPES = {
    **dict.fromkeys(("in_ordering", "has_tag", "player_exists"), "bool"),
    **dict.fromkeys(("all_equal", "any_card", "all_cards"), "bool"),
    **dict.fromkeys(("order_index", "count", "hand_size", "min_val", "max_val"), "int"),
    **dict.fromkeys(("without", "players_with_tag", "players_without_tag"), "list"),
    **dict.fromkeys(("next_player_id", "player_name"), "string"),
}
_ORDERING_QUERIES = ("order_index", "in_ordering")
_ATTRIBUTE_QUERIES = ("all_equal", "any_card", "all_cards")
_PLAYER_ATTRIBUTES = {
    "id": "string",
    "username": "string",
    "tags": "list",
    "hand_size": "int",
}

_FITTING = {
    "bool": ("bool",),
    "int": ("int",),
    "string": ("string",),
    "list": ("list",),
    "value": ("null", "bool", "int", "string"),
}

MAX_IF_DEPTH = 32
"""How many ``if`` effects can be inside each other."""

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PARAMETER_TYPES = {"string": str, "integer": int, "boolean": bool, "option": str}
_EXPRESSION_TYPES = {str: "string", int: "int", bool: "bool"}


def _fault(path: str, message: str) -> InvalidConfigError:
    return InvalidConfigError(f"{message} ({path})")


def _object(value: object, path: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise _fault(path, "must be an object")
    return value


def _array(value: object, path: str) -> Sequence[object]:
    # A loaded config holds tuples.
    if not isinstance(value, (list, tuple)):
        raise _fault(path, "must be a list")
    return value


def _keys(
    value: object, path: str, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> Mapping[str, object]:
    """An object with all of *required* and nothing outside *optional*."""
    entry = _object(value, path)
    for key in entry:
        if key not in required and key not in optional:
            raise _fault(f"{path}.{key}", "unknown key")
    for key in required:
        if key not in entry:
            raise _fault(f"{path}.{key}", "missing key")
    return entry


def _text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fault(path, "must be a non-empty string")
    return value


def _typed(value: object, kind: type, path: str) -> object:
    """*value* of exactly *kind*, so that a bool is not an int."""
    if type(value) is not kind:
        raise _fault(path, f"must be of type {kind.__name__}")
    return value


@dataclass(frozen=True)
class _Scope:
    """What the expressions and effects of one place can use."""

    place: str
    names: Mapping[str, str]
    params: Mapping[str, str] = field(default_factory=dict)  # name: type
    if_depth: int = 0


def _scope(place: str) -> _Scope:
    return _Scope(place, _PLACE_NAMES[place])


def _children(node: Node) -> tuple[Node, ...]:
    match node:
        case ListLiteral(items=found) | Call(args=found) | BoolOp(operands=found):
            return found
        case Attribute(target=child) | Not(operand=child):
            return (child,)
        case Compare(left=left, right=right) | Coalesce(left=left, right=right):
            return (left, right)
    return ()


def _result_type(node: Node, scope: _Scope) -> str | None:
    """The type of the outermost part of *node*, or ``None`` if not known."""
    match node:
        case Literal(value=None):
            return "null"
        case Literal(value=bool()):
            return "bool"
        case Literal(value=int()):
            return "int"
        case Literal():
            return "string"
        case ListLiteral():
            return "list"
        case Compare() | Not() | BoolOp():
            return "bool"
        case Name():
            return scope.names[node.name]
        case Call():
            return _QUERY_TYPES.get(node.name)
        case Attribute(target=Name(name="params"), name=name):
            return scope.params[name]
        case Attribute(target=Name(name=owner), name=name):
            match scope.names[owner]:
                case "player":
                    return _PLAYER_ATTRIBUTES[name]
                case "card":
                    return "string"
    return None


class _Checker:
    def __init__(self, config: GameConfig) -> None:
        self.attributes = frozenset(
            name for card in config.deck or () for name in card
        ) | {"card_id"}
        self.rules: Mapping[str, object] = {}

    # --- sections ---------------------------------------------------------

    def check(self, value: object) -> None:
        self.rules = _keys(
            value,
            "rules",
            ("actions",),
            ("orderings", "initial_vars", "turn_order", "setup", "choices",
             "triggers", "public_state_view"),
        )
        # Declarations first: expressions refer to them.
        self._orderings()
        self._variables()
        self._turn_order()
        choices = _object(self.rules.get("choices", {}), "rules.choices")
        actions = _object(self.rules["actions"], "rules.actions")
        if not actions:
            raise _fault("rules.actions", "needs at least one action")
        for name, action in actions.items():
            self._action(name, action, f"rules.actions.{name}")
        for name, choice in choices.items():
            self._choice(choice, f"rules.choices.{name}")
        self._setup()
        triggers = _keys(
            self.rules.get("triggers", {}), "rules.triggers", (), ("on_player_removed",)
        )
        self._effects(
            triggers.get("on_player_removed", []),
            "rules.triggers.on_player_removed",
            _scope("on_player_removed"),
        )
        self._public_state_view()

    def _setup(self) -> None:
        if "setup" in self.rules:
            setup = _keys(self.rules["setup"], "rules.setup", ("effects",))
            self._effects(setup["effects"], "rules.setup.effects", _scope("setup"))

    def _public_state_view(self) -> None:
        view = _array(
            self.rules.get("public_state_view", []), "rules.public_state_view"
        )
        seen: set[str] = set()
        for index, value in enumerate(view):
            path = f"rules.public_state_view[{index}]"
            entry = _keys(value, path, ("key", "label", "value"))
            key = _text(entry["key"], f"{path}.key")
            if key in seen:
                raise _fault(f"{path}.key", "repeats a key")
            seen.add(key)
            _text(entry["label"], f"{path}.label")
            self._expression(
                entry["value"], f"{path}.value", _scope("public_state_view"), "value"
            )

    def _orderings(self) -> None:
        orderings = _object(self.rules.get("orderings", {}), "rules.orderings")
        for name, items in orderings.items():
            path = f"rules.orderings.{name}"
            items = _array(items, path)
            if not items or not all(isinstance(item, str) for item in items):
                raise _fault(path, "must be a non-empty list of strings")
            if len(set(items)) != len(items):
                raise _fault(path, "repeats a value")

    def _variables(self) -> None:
        variables = _object(self.rules.get("initial_vars", {}), "rules.initial_vars")
        for name, value in variables.items():
            path = f"rules.initial_vars.{name}"
            if not _IDENT.fullmatch(name) or name in KEYWORDS or name.startswith("__"):
                raise _fault(path, "not a usable variable name")
            if value is not None and not isinstance(value, (bool, int, str)):
                raise _fault(path, "must start as null, a bool, an int or a string")

    def _turn_order(self) -> None:
        path = "rules.turn_order"
        turn = _keys(self.rules.get("turn_order", {}), path, (), ("skip_tagged",))
        if turn.get("skip_tagged") is not None:
            _text(turn["skip_tagged"], f"{path}.skip_tagged")

    def _action(self, name: str, value: object, path: str) -> None:
        if name == "choose" or not name:
            raise _fault(path, "this action name is reserved or empty")
        action = _keys(
            value,
            path,
            ("effects", "past_tense"),
            ("kind", "style", "label", "min_cards", "max_cards", "params_schema",
             "validate", "counts_as_turn"),
        )
        _text(action["past_tense"], f"{path}.past_tense")
        if "style" in action and action["style"] not in ("primary", "secondary"):
            raise _fault(f"{path}.style", "must be primary or secondary")
        if "label" in action:
            _text(action["label"], f"{path}.label")
        low = _typed(action.get("min_cards", 0), int, f"{path}.min_cards")
        high = _typed(action.get("max_cards", 0), int, f"{path}.max_cards")
        if not 0 <= low <= high:
            raise _fault(f"{path}.min_cards", "needs 0 <= min_cards <= max_cards")
        kind = action.get("kind", "card_selection" if high else "simple")
        if kind not in ("card_selection", "simple"):
            raise _fault(f"{path}.kind", "must be card_selection or simple")
        if (kind == "card_selection") != (high > 0):
            needed = "at least 1" if kind == "card_selection" else "0 or left out"
            raise _fault(f"{path}.max_cards", f"must be {needed} for {kind}")
        _typed(action.get("counts_as_turn", True), bool, f"{path}.counts_as_turn")
        params = _object(action.get("params_schema", {}), f"{path}.params_schema")
        for param, described in params.items():
            self._parameter(param, described, f"{path}.params_schema.{param}")
        types = {
            param: _EXPRESSION_TYPES[_PARAMETER_TYPES[described["type"]]]
            for param, described in params.items()
        }
        scope = replace(_scope("actions"), params=types)
        guards = _array(action.get("validate", []), f"{path}.validate")
        for index, guard in enumerate(guards):
            self._guard(guard, f"{path}.validate[{index}]", scope)
        self._effects(action["effects"], f"{path}.effects", scope)

    def _parameter(self, name: str, value: object, path: str) -> None:
        if name == "card_ids":
            raise _fault(path, "'card_ids' can't be a parameter")
        entry = _object(value, path)
        kind = entry.get("type")
        if not isinstance(kind, str) or kind not in _PARAMETER_TYPES:
            raise _fault(f"{path}.type", "unknown parameter type")
        extra = {"integer": ("min", "max"), "option": ("options",)}.get(kind, ())
        _keys(entry, path, ("type",), ("label", "required", "default", *extra))
        if "label" in entry:
            _text(entry["label"], f"{path}.label")
        _typed(entry.get("required", True), bool, f"{path}.required")
        for bound in ("min", "max"):
            if bound in entry:
                _typed(entry[bound], int, f"{path}.{bound}")
        if "min" in entry and "max" in entry and entry["min"] > entry["max"]:
            raise _fault(f"{path}.min", "'min' is larger than 'max'")
        options: tuple[object, ...] = ()
        if kind == "option":
            if "options" not in entry:
                raise _fault(f"{path}.options", "missing key")
            options = self._parameter_options(entry["options"], f"{path}.options")
        if "default" not in entry:
            return
        default = _typed(entry["default"], _PARAMETER_TYPES[kind], f"{path}.default")
        if kind == "option" and default not in options:
            raise _fault(f"{path}.default", "is not one of the options")
        if kind == "integer" and not (
            entry.get("min", default) <= default <= entry.get("max", default)
        ):
            raise _fault(f"{path}.default", "is outside 'min' and 'max'")

    def _parameter_options(self, value: object, path: str) -> tuple[str, ...]:
        """Check the option objects of a parameter and return their values."""
        options = _array(value, path)
        if not options:
            raise _fault(path, "must not be empty")
        values: list[str] = []
        for index, option in enumerate(options):
            where = f"{path}[{index}]"
            entry = _keys(option, where, ("value", "label"))
            for key, text in entry.items():
                _text(text, f"{where}.{key}")
            if entry["value"] in values:
                raise _fault(f"{where}.value", "repeats a value")
            values.append(entry["value"])
        return tuple(values)

    def _guard(self, value: object, path: str, scope: _Scope) -> None:
        guard = _keys(value, path, ("when", "error_message"), ("error_type",))
        _text(guard["error_message"], f"{path}.error_message")
        error_type = guard.get("error_type", "invalid_action")
        if error_type not in ("invalid_action", "invalid_card"):
            raise _fault(f"{path}.error_type", "must be invalid_action or invalid_card")
        self._expression(guard["when"], f"{path}.when", scope, "bool")

    def _choice(self, value: object, path: str) -> None:
        choice = _keys(value, path, ("prompt", "options", "on_resolve"), ("on_cancel",))
        _text(choice["prompt"], f"{path}.prompt")
        self._choice_options(choice["options"], f"{path}.options")
        self._effects(choice["on_resolve"], f"{path}.on_resolve", _scope("choices"))
        self._effects(
            choice.get("on_cancel", []), f"{path}.on_cancel", _scope("on_cancel")
        )

    def _choice_options(self, value: object, path: str) -> None:
        options = _array(value, path)
        if not options:
            raise _fault(path, "must not be empty")
        seen: set[str] = set()
        for index, option in enumerate(options):
            text = _text(option, f"{path}[{index}]")
            if text in seen:
                raise _fault(f"{path}[{index}]", "repeats a value")
            seen.add(text)

    # --- effects ----------------------------------------------------------

    def _effects(self, value: object, path: str, scope: _Scope) -> None:
        for index, effect in enumerate(_array(value, path)):
            self._effect(effect, f"{path}[{index}]", scope)

    def _effect(self, value: object, path: str, scope: _Scope) -> None:
        effect = _object(value, path)
        if "do" not in effect and "if" in effect:
            if scope.if_depth == MAX_IF_DEPTH:
                raise _fault(path, f"'if' nested more than {MAX_IF_DEPTH} deep")
            _keys(effect, path, ("if", "then"), ("else",))
            self._expression(effect["if"], f"{path}.if", scope, "bool")
            inner = replace(scope, if_depth=scope.if_depth + 1)
            self._effects(effect["then"], f"{path}.then", inner)
            self._effects(effect.get("else", []), f"{path}.else", inner)
            return
        name = effect.get("do")
        block = PRIMITIVE_REGISTRY.get(name) if isinstance(name, str) else None
        if block is None:
            raise _fault(f"{path}.do", f"unknown primitive {name!r}")
        if scope.place not in block.places:
            raise _fault(f"{path}.do", f"'{name}' is not allowed in {scope.place}")
        _keys(effect, path, ("do",), ("if", *block.arguments))
        if "if" in effect:
            self._expression(effect["if"], f"{path}.if", scope, "bool")
        for key, argument in block.arguments.items():
            where = f"{path}.{key}"
            if key in effect:
                self._argument(effect[key], argument, where, scope, key)
            elif argument.required:
                raise _fault(where, "missing argument")
            elif (
                argument.kind == "expr"
                and isinstance(argument.default, str)
                and argument.default.partition(".")[0] not in scope.names
            ):
                raise _fault(where, f"missing argument, required in {scope.place}")
        if name == "move_cards":
            if effect.get("from", "hand") == effect.get("to", "table"):
                raise _fault(f"{path}.to", "'from' and 'to' must differ")

    def _argument(
        self, value: object, argument: Argument, path: str, scope: _Scope, key: str
    ) -> None:
        if argument.kind == "name":
            name = _text(value, path)
            if argument.choices and name not in argument.choices:
                raise _fault(path, f"must be one of {', '.join(argument.choices)}")
            declared = argument.declared_in
            if declared is not None and name not in self.rules.get(declared, {}):
                raise _fault(path, f"'{name}' is not declared in rules.{declared}")
            return
        if argument.kind == "bool":
            _typed(value, bool, path)
            return
        if key == "where":
            scope = replace(scope, names={**scope.names, "card": "card"})
        node = self._expression(value, path, scope, argument.result)
        if argument.minimum is not None and isinstance(node, Literal):
            if node.value < argument.minimum:
                raise _fault(path, f"must be at least {argument.minimum}")

    # --- expressions ------------------------------------------------------

    def _expression(
        self, value: object, path: str, scope: _Scope, wanted: str | None
    ) -> Node:
        """Check one expression, or a JSON null, bool or int in its place."""
        if value is None or isinstance(value, (bool, int)):
            node: Node = Literal(value)
        elif isinstance(value, str):
            node = parse(value, path=path)
            self._node(node, path, scope)
        else:
            raise _fault(path, "must be an expression, null, a bool or an int")
        found = _result_type(node, scope)
        if wanted is not None and found is not None and found not in _FITTING[wanted]:
            raise _fault(path, f"gives a {found} where a {wanted} is needed")
        return node

    def _node(self, node: Node, path: str, scope: _Scope) -> None:
        def fail(message: str) -> ExpressionEvalError:
            return ExpressionEvalError(message, path=path, column=node.column)

        match node:
            case Name():
                if node.name not in scope.names:
                    raise fail(
                        f"unknown name '{node.name}' in {scope.place}; "
                        "text needs inner quotes"
                    )
            case Call():
                function = QUERY_FUNCTIONS.get(node.name)
                if function is None:
                    raise fail(f"unknown function '{node.name}'")
                if not function.min_args <= len(node.args) <= function.max_args:
                    raise fail(f"wrong number of arguments for '{node.name}'")
        for child in _children(node):
            self._node(child, path, scope)
        # After the children, so that an unknown name is reported as such.
        match node:
            case Call() if node.name in _ORDERING_QUERIES:
                ordering = node.args[0]
                if not isinstance(ordering, Literal) or not isinstance(
                    ordering.value, str
                ):
                    raise fail(f"'{node.name}' needs a quoted ordering name")
                if ordering.value not in self.rules.get("orderings", {}):
                    raise fail(f"unknown ordering '{ordering.value}'")
            case Call() if node.name in _ATTRIBUTE_QUERIES and len(node.args) > 1:
                attribute = node.args[1]
                if isinstance(attribute, Literal) and attribute.value not in self.attributes:
                    raise fail(f"no card has the attribute {attribute.value!r}")
            case Attribute(target=Name(name=owner), name=name):
                known = {
                    "vars": self.rules.get("initial_vars", {}),
                    "params": scope.params,
                    "card": self.attributes,
                    "top_card": self.attributes,
                    "player": _PLAYER_ATTRIBUTES,
                    "removed_player": _PLAYER_ATTRIBUTES,
                }.get(owner)
                if known is not None and name not in known:
                    raise fail(f"'{owner}' has no '{name}'")


def validate_rules(config: GameConfig) -> None:
    """Raise ``InvalidConfigError`` if the rules of *config* have a fault.

    The message names the JSON path, and the column for a fault inside an
    expression. A config without rules uses the default ones and passes.
    """
    if config.rules is None:
        return
    try:
        _Checker(config).check(config.rules)
    except InterpreterError as error:
        raise InvalidConfigError(str(error)) from error


__all__ = ["validate_rules"]

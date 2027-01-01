"""Game configuration contract and JSON loader/validator."""

from __future__ import annotations

import itertools
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import MappingProxyType
from typing import Any

from cardy.contracts.engine import freeze_custom_state
from cardy.contracts.errors import InvalidConfigError

_REQUIRED_INT_FIELDS = (
    "deck_size",
    "initial_hand_size",
    "min_players",
    "max_players",
)

_END_CONDITIONS = ("empty_hand",)

# DEPRECATED — remove in S3-G1
HOOK_NAMES = (
    "validate_action",
    "apply_action",
    "next_turn",
    "check_end",
    "on_player_removed",
)

_HOOK_PATH_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
    r":[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)

_KNOWN_FIELDS = frozenset(
    (
        *_REQUIRED_INT_FIELDS,
        "game_name",
        "end_condition",
        "max_turns",
        "shuffle_seed",
        "deck",
        "hooks",
        "rules",
        "card_display",
    )
)


_GROUP_KEYS = ("attributes", "for_each", "copies")

_TEMPLATE_KEYS = ("corner_template", "center_template", "short_template", "label_template")
_MAP_KEYS = ("display_maps", "center_maps", "symbol_maps", "badge_map")
_CARD_DISPLAY_KEYS = frozenset(
    (*_TEMPLATE_KEYS, *_MAP_KEYS, "accent_attr", "accent_colors")
)
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _validate_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidConfigError(
            f"Config field '{field_name}' must be an integer, got {type(value).__name__}."
        )
    if value <= 0:
        raise InvalidConfigError(
            f"Config field '{field_name}' must be a positive integer, got {value}."
        )
    return value


def _normalize_hooks(value: Any) -> Mapping[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise InvalidConfigError(
            f"Config field 'hooks' must be an object or null, got {type(value).__name__}."
        )
    hooks: dict[str, str] = {}
    for name, path in value.items():
        if not isinstance(name, str) or name not in HOOK_NAMES:
            raise InvalidConfigError(
                f"Unknown hook name {name!r} in 'hooks'; expected one of "
                f"{', '.join(HOOK_NAMES)}."
            )
        if not isinstance(path, str) or not _HOOK_PATH_RE.match(path):
            raise InvalidConfigError(
                f"Hook '{name}' must be a 'module.path:callable' string, got {path!r}."
            )
        hooks[name] = path
    return MappingProxyType(hooks)


def _check_card_attribute(where: str, name: Any, attr: Any) -> None:
    if not isinstance(name, str) or not name.strip():
        raise InvalidConfigError(f"{where} has an invalid attribute name {name!r}.")
    if name == "card_id":
        raise InvalidConfigError(
            f"{where} must not define 'card_id'; ids are assigned by the engine."
        )
    if not isinstance(attr, str) or not attr.strip():
        raise InvalidConfigError(
            f"{where} attribute '{name}' must be a non-empty string, got {attr!r}."
        )


def _deck_size_error(deck_size: int, count: int) -> InvalidConfigError:
    return InvalidConfigError(
        f"Config field 'deck_size' ({deck_size}) must equal the number "
        f"of cards in 'deck' ({count})."
    )


def _parse_group(
    where: str, group: Any
) -> tuple[Mapping[str, str], Mapping[str, Any], int]:
    """Check one deck group and return its (attributes, for_each, copies)."""
    if not isinstance(group, Mapping):
        raise InvalidConfigError(f"{where} must be an object, got {type(group).__name__}.")
    unknown = sorted(str(key) for key in group if key not in _GROUP_KEYS)
    if unknown:
        raise InvalidConfigError(f"{where} has unknown key(s): {', '.join(unknown)}.")
    if "attributes" not in group and "for_each" not in group:
        raise InvalidConfigError(f"{where} needs 'attributes' or 'for_each'.")
    for key in ("attributes", "for_each"):
        if key in group and (not isinstance(group[key], Mapping) or not group[key]):
            raise InvalidConfigError(f"{where}.{key} must be a non-empty object.")

    attributes = group.get("attributes", {})
    for name, attr in attributes.items():
        _check_card_attribute(f"{where}.attributes", name, attr)

    for_each = group.get("for_each", {})
    for name, values in for_each.items():
        if not isinstance(values, (list, tuple)) or not values:
            raise InvalidConfigError(
                f"{where}.for_each attribute '{name}' must be a non-empty list."
            )
        for attr in values:
            _check_card_attribute(f"{where}.for_each", name, attr)
        if len(set(values)) != len(values):
            raise InvalidConfigError(f"{where}.for_each attribute '{name}' repeats a value.")

    both = sorted(set(attributes) & set(for_each))
    if both:
        raise InvalidConfigError(
            f"{where} sets {', '.join(both)} in both 'attributes' and 'for_each'."
        )

    copies = group.get("copies", 1)
    if isinstance(copies, bool) or not isinstance(copies, int) or copies < 1:
        raise InvalidConfigError(f"{where}.copies must be an integer >= 1, got {copies!r}.")
    return attributes, for_each, copies


def _expand_groups(groups: Any, deck_size: int) -> tuple[Mapping[str, str], ...]:
    if not isinstance(groups, (list, tuple)) or not groups:
        raise InvalidConfigError("Config field 'deck.groups' must be a non-empty list.")
    parsed = [_parse_group(f"deck.groups[{i}]", group) for i, group in enumerate(groups)]
    # Compare the count first, so that a huge 'copies' is never expanded.
    count = sum(
        copies * math.prod(len(values) for values in for_each.values())
        for _, for_each, copies in parsed
    )
    if count != deck_size:
        raise _deck_size_error(deck_size, count)

    cards: list[Mapping[str, str]] = []
    for attributes, for_each, copies in parsed:
        for combination in itertools.product(*for_each.values()):
            card = MappingProxyType({**attributes, **dict(zip(for_each, combination))})
            cards.extend([card] * copies)
    return tuple(cards)


def _normalize_deck(value: Any, deck_size: int) -> tuple[Mapping[str, str], ...] | None:
    if value is None:
        return None
    if isinstance(value, Mapping) and set(value) == {"groups"}:
        return _expand_groups(value["groups"], deck_size)
    if not isinstance(value, (list, tuple)):
        raise InvalidConfigError(
            "Config field 'deck' must be a list of card objects, an object with "
            f"one key 'groups', or null, got {type(value).__name__}."
        )
    if not value:
        raise InvalidConfigError("Config field 'deck' must not be empty.")
    cards: list[Mapping[str, str]] = []
    for index, card in enumerate(value):
        if not isinstance(card, Mapping):
            raise InvalidConfigError(
                f"Deck entry {index} must be an object, got {type(card).__name__}."
            )
        if not card:
            raise InvalidConfigError(f"Deck entry {index} must not be empty.")
        for name, attr in card.items():
            _check_card_attribute(f"Deck entry {index}", name, attr)
        cards.append(MappingProxyType(dict(card)))
    if len(cards) != deck_size:
        raise _deck_size_error(deck_size, len(cards))
    return tuple(cards)


def _normalize_object(value: Any, field_name: str) -> Mapping[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise InvalidConfigError(
            f"Config field '{field_name}' must be an object or null, got {type(value).__name__}."
        )
    return freeze_custom_state(value)


def _check_text(where: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        raise InvalidConfigError(f"{where} must be a non-empty string, got {value!r}.")


def _check_mapping(where: str, value: Any) -> None:
    if not isinstance(value, Mapping):
        raise InvalidConfigError(f"{where} must be an object, got {type(value).__name__}.")
    if any(not isinstance(key, str) or not key.strip() for key in value):
        raise InvalidConfigError(f"{where} has an empty or non-text name.")


def _check_attribute_exists(where: str, name: str, attributes: frozenset[str]) -> None:
    if name not in attributes:
        raise InvalidConfigError(
            f"{where} names the attribute {name!r}, which no card in 'deck' has."
        )


def _check_card_display(
    display: Mapping[str, Any], deck: tuple[Mapping[str, str], ...] | None
) -> None:
    unknown = sorted(str(key) for key in display if key not in _CARD_DISPLAY_KEYS)
    if unknown:
        raise InvalidConfigError(f"card_display has unknown key(s): {', '.join(unknown)}.")
    attributes = frozenset(name for card in deck or () for name in card)

    for key in _TEMPLATE_KEYS:
        if key not in display:
            continue
        where = f"card_display.{key}"
        template = display[key]
        _check_text(where, template)
        rest = _PLACEHOLDER_RE.sub("", template)
        if "{" in rest or "}" in rest:
            raise InvalidConfigError(
                f"{where} has a stray '{{' or '}}' outside a '{{name}}' placeholder: "
                f"{template!r}."
            )
        for name in _PLACEHOLDER_RE.findall(template):
            _check_attribute_exists(where, name, attributes)

    for key in _MAP_KEYS:
        if key not in display:
            continue
        where = f"card_display.{key}"
        _check_mapping(where, display[key])
        for name, values in display[key].items():
            _check_attribute_exists(where, name, attributes)
            _check_mapping(f"{where}.{name}", values)
            for value, text in values.items():
                entry = f"{where}.{name}.{value}"
                if key == "badge_map" and isinstance(text, tuple):
                    if not text:
                        raise InvalidConfigError(f"{entry} must not be an empty list.")
                    for item in text:
                        _check_text(entry, item)
                else:
                    _check_text(entry, text)

    if "accent_attr" in display:
        _check_text("card_display.accent_attr", display["accent_attr"])
        _check_attribute_exists(
            "card_display.accent_attr", display["accent_attr"], attributes
        )

    if "accent_colors" in display:
        colors = display["accent_colors"]
        _check_mapping("card_display.accent_colors", colors)
        for value, color in colors.items():
            if not isinstance(color, str) or not _HEX_COLOR_RE.fullmatch(color):
                raise InvalidConfigError(
                    f"card_display.accent_colors.{value} must be a '#rrggbb' color, "
                    f"got {color!r}."
                )

    has_attr = "accent_attr" in display
    has_colors = "accent_colors" in display
    only_default = has_colors and set(display["accent_colors"]) == {"default"}
    if has_attr != has_colors and not only_default:
        raise InvalidConfigError(
            "card_display.accent_attr and card_display.accent_colors must be given together."
        )


def _thaw(value: Any) -> Any:
    """Return plain dicts and lists for a deep-frozen JSON value."""
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _validate_optional_int(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidConfigError(
            f"Config field '{field_name}' must be an integer or null, got {type(value).__name__}."
        )
    return value


def _rebuild_config(values: dict[str, Any]) -> GameConfig:
    return GameConfig(**values)


@dataclass(frozen=True, slots=True)
class GameConfig:
    """Validated configuration contract passed when hosting a game.

    ``end_condition`` names the rule that ends a game; only ``"empty_hand"``
    exists today. ``max_turns`` optionally caps the number of turns (``None``
    means no cap). ``shuffle_seed`` makes shuffling reproducible (``None``
    means a random shuffle); it is host-side only and must never be sent to
    clients.

    ``deck`` optionally lists card definitions, e.g.
    ``[{"shape": "circle", "size": "2"}, ...]``. Each entry is a non-empty
    object of non-empty string attributes (no ``card_id``). A JSON file may
    give ``{"groups": [...]}`` instead, which is expanded to that list here.
    ``None`` means blank cards. ``hooks`` optionally maps a hook name from
    ``HOOK_NAMES`` to a ``"module.path:callable"`` string.
    Only the string syntax is checked here. ``rules`` is an optional object
    that is only frozen here; the rule interpreter validates its content.
    ``card_display`` optionally says how cards look; it is checked here.
    """

    deck_size: int
    initial_hand_size: int
    min_players: int
    max_players: int
    game_name: str = "cardy"
    end_condition: str = "empty_hand"
    max_turns: int | None = None
    shuffle_seed: int | None = None
    deck: tuple[Mapping[str, str], ...] | None = field(default=None, hash=False)
    hooks: Mapping[str, str] | None = field(default=None, hash=False)
    rules: Mapping[str, Any] | None = field(default=None, hash=False)
    card_display: Mapping[str, Any] | None = field(default=None, hash=False)

    def __reduce__(self) -> tuple[Any, ...]:
        # mappingproxy cannot be pickled or deep-copied; rebuild from plain containers.
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        if self.deck is not None:
            values["deck"] = [dict(card) for card in self.deck]
        if self.hooks is not None:
            values["hooks"] = dict(self.hooks)
        values["rules"] = _thaw(self.rules)
        values["card_display"] = _thaw(self.card_display)
        return (_rebuild_config, (values,))

    def __post_init__(self) -> None:
        _validate_positive_int(self.deck_size, "deck_size")
        _validate_positive_int(self.initial_hand_size, "initial_hand_size")
        _validate_positive_int(self.min_players, "min_players")
        _validate_positive_int(self.max_players, "max_players")

        if not isinstance(self.game_name, str) or not self.game_name.strip():
            raise InvalidConfigError(
                "Config field 'game_name' must be a non-empty string."
            )

        if self.min_players < 2:
            raise InvalidConfigError(
                f"Config field 'min_players' must be at least 2, got {self.min_players}."
            )

        if self.max_players < self.min_players:
            raise InvalidConfigError(
                f"Config field 'max_players' ({self.max_players}) must be >= 'min_players' ({self.min_players})."
            )

        if self.initial_hand_size * self.min_players > self.deck_size:
            raise InvalidConfigError(
                "Config constraint failed: initial_hand_size * min_players "
                f"({self.initial_hand_size * self.min_players}) exceeds deck_size ({self.deck_size})."
            )

        if self.initial_hand_size * self.max_players > self.deck_size:
            raise InvalidConfigError(
                "Config constraint failed: initial_hand_size * max_players "
                f"({self.initial_hand_size * self.max_players}) exceeds deck_size ({self.deck_size})."
            )

        if (
            not isinstance(self.end_condition, str)
            or self.end_condition not in _END_CONDITIONS
        ):
            raise InvalidConfigError(
                "Config field 'end_condition' must be one of "
                f"{', '.join(_END_CONDITIONS)}, got {self.end_condition!r}."
            )

        _validate_optional_int(self.max_turns, "max_turns")
        if self.max_turns is not None and self.max_turns < 1:
            raise InvalidConfigError(
                f"Config field 'max_turns' must be at least 1 or null, got {self.max_turns}."
            )

        _validate_optional_int(self.shuffle_seed, "shuffle_seed")

        object.__setattr__(self, "deck", _normalize_deck(self.deck, self.deck_size))
        object.__setattr__(self, "hooks", _normalize_hooks(self.hooks))
        object.__setattr__(self, "rules", _normalize_object(self.rules, "rules"))
        object.__setattr__(
            self, "card_display", _normalize_object(self.card_display, "card_display")
        )
        if self.card_display is not None:
            _check_card_display(self.card_display, self.deck)

    @classmethod
    def from_dict(cls, data: Any) -> GameConfig:
        """Build and validate a GameConfig from a mapping."""
        if not isinstance(data, Mapping):
            raise InvalidConfigError(
                f"Config payload must be a JSON object/mapping, got {type(data).__name__}."
            )

        missing = [field for field in _REQUIRED_INT_FIELDS if field not in data]
        if missing:
            raise InvalidConfigError(
                f"Missing required config field(s): {', '.join(missing)}."
            )

        unknown = sorted(str(key) for key in data if key not in _KNOWN_FIELDS)
        if unknown:
            raise InvalidConfigError(
                f"Unknown config field(s): {', '.join(unknown)}."
            )

        game_name = data.get("game_name", "cardy")
        return cls(
            deck_size=data["deck_size"],
            initial_hand_size=data["initial_hand_size"],
            min_players=data["min_players"],
            max_players=data["max_players"],
            game_name=game_name,
            end_condition=data.get("end_condition", "empty_hand"),
            max_turns=data.get("max_turns"),
            shuffle_seed=data.get("shuffle_seed"),
            deck=data.get("deck"),
            hooks=data.get("hooks"),
            rules=data.get("rules"),
            card_display=data.get("card_display"),
        )

    @classmethod
    def from_json_file(cls, path: str | Path) -> GameConfig:
        """Load and validate a GameConfig from a UTF-8 JSON file."""
        file_path = Path(path)
        try:
            raw_text = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise InvalidConfigError(
                f"Unable to read config file '{file_path}': {exc}"
            ) from exc
        except UnicodeDecodeError as exc:
            raise InvalidConfigError(
                f"Config file '{file_path}' is not valid UTF-8: {exc}"
            ) from exc

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise InvalidConfigError(
                f"Config file '{file_path}' contains invalid JSON: {exc}"
            ) from exc

        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        data: dict[str, Any] = {
            "deck_size": self.deck_size,
            "initial_hand_size": self.initial_hand_size,
            "min_players": self.min_players,
            "max_players": self.max_players,
            "game_name": self.game_name,
            "end_condition": self.end_condition,
            "max_turns": self.max_turns,
            "shuffle_seed": self.shuffle_seed,
        }
        if self.deck is not None:
            data["deck"] = [dict(card) for card in self.deck]
        if self.hooks is not None:
            data["hooks"] = dict(self.hooks)
        if self.rules is not None:
            data["rules"] = _thaw(self.rules)
        if self.card_display is not None:
            data["card_display"] = _thaw(self.card_display)
        return data


__all__ = ["HOOK_NAMES", "GameConfig"]

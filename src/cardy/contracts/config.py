"""Game configuration contract and JSON loader/validator."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cardy.contracts.errors import InvalidConfigError

_REQUIRED_INT_FIELDS = (
    "deck_size",
    "initial_hand_size",
    "min_players",
    "max_players",
)

_END_CONDITIONS = ("empty_hand",)

_KNOWN_FIELDS = frozenset(
    (
        *_REQUIRED_INT_FIELDS,
        "game_name",
        "end_condition",
        "max_turns",
        "shuffle_seed",
    )
)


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


def _validate_optional_int(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidConfigError(
            f"Config field '{field_name}' must be an integer or null, got {type(value).__name__}."
        )
    return value


@dataclass(frozen=True, slots=True)
class GameConfig:
    """Validated configuration contract passed when hosting a game.

    ``end_condition`` names the rule that ends a game; only ``"empty_hand"``
    exists today. ``max_turns`` optionally caps the number of turns (``None``
    means no cap). ``shuffle_seed`` makes shuffling reproducible (``None``
    means a random shuffle); it is host-side only and must never be sent to
    clients.
    """

    deck_size: int
    initial_hand_size: int
    min_players: int
    max_players: int
    game_name: str = "cardy"
    end_condition: str = "empty_hand"
    max_turns: int | None = None
    shuffle_seed: int | None = None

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
        return {
            "deck_size": self.deck_size,
            "initial_hand_size": self.initial_hand_size,
            "min_players": self.min_players,
            "max_players": self.max_players,
            "game_name": self.game_name,
            "end_condition": self.end_condition,
            "max_turns": self.max_turns,
            "shuffle_seed": self.shuffle_seed,
        }


__all__ = ["GameConfig"]

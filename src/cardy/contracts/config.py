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


@dataclass(frozen=True, slots=True)
class GameConfig:
    """Validated configuration contract passed when hosting a game."""

    deck_size: int
    initial_hand_size: int
    min_players: int
    max_players: int
    game_name: str = "cardy"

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

        game_name = data.get("game_name", "cardy")
        return cls(
            deck_size=data["deck_size"],
            initial_hand_size=data["initial_hand_size"],
            min_players=data["min_players"],
            max_players=data["max_players"],
            game_name=game_name,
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
        }


__all__ = ["GameConfig"]

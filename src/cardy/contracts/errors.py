"""Domain and engine boundary exceptions for cardy."""


class EngineError(Exception):
    """Base exception for engine and configuration boundary errors."""

    code: str = "ENGINE_ERROR"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code or type(self).code


class OutOfTurnError(EngineError):
    """Raised when a player attempts an action outside their turn."""

    code: str = "OUT_OF_TURN"


class InvalidCardError(EngineError):
    """Raised when a player attempts to play an invalid or unowned card."""

    code: str = "INVALID_CARD"


class InvalidActionError(EngineError):
    """Raised when an action is invalid in the current game state."""

    code: str = "INVALID_ACTION"


class PlayerNotFoundError(EngineError):
    """Raised when an operation references an unknown player ID."""

    code: str = "PLAYER_NOT_FOUND"


class InvalidConfigError(EngineError):
    """Raised when a GameConfig definition is missing or invalid."""

    code: str = "INVALID_CONFIG"


__all__ = [
    "EngineError",
    "InvalidActionError",
    "InvalidCardError",
    "InvalidConfigError",
    "OutOfTurnError",
    "PlayerNotFoundError",
]

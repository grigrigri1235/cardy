"""Boundary contracts for cardy Networking and UI."""

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    ACTION_PASS,
    ACTION_PLAY,
    CUSTOM_STATE_PASSED_PLAYERS,
    CardProtocol,
    EngineResult,
    GameAction,
    GameEngineProtocol,
    GamePhase,
    GameStateProtocol,
    HandProtocol,
    LastAction,
    PlayCardAction,
    PlayerProtocol,
    TableProtocol,
    freeze_custom_state,
)
from cardy.contracts.errors import (
    EngineError,
    InvalidActionError,
    InvalidCardError,
    InvalidConfigError,
    OutOfTurnError,
    PlayerNotFoundError,
)

__all__ = [
    "ACTION_PASS",
    "ACTION_PLAY",
    "CUSTOM_STATE_PASSED_PLAYERS",
    "CardProtocol",
    "EngineError",
    "EngineResult",
    "GameAction",
    "GameConfig",
    "GameEngineProtocol",
    "GamePhase",
    "GameStateProtocol",
    "HandProtocol",
    "InvalidActionError",
    "InvalidCardError",
    "InvalidConfigError",
    "LastAction",
    "OutOfTurnError",
    "PlayCardAction",
    "PlayerNotFoundError",
    "PlayerProtocol",
    "TableProtocol",
    "freeze_custom_state",
]

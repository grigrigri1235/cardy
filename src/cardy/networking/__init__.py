"""Networking layer for cardy (TCP server, client, lobby, state sync, and errors)."""

from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.client import (
    CardyClient,
    ClientError,
    ClientValidationError,
    ConnectionClosedError,
)
from cardy.networking.disconnect import DisconnectCoordinator
from cardy.networking.errors import (
    ErrorPayload,
    ErrorResponder,
    format_error,
    sanitize_error_code,
    sanitize_error_message,
)
from cardy.networking.lobby import (
    LobbyError,
    LobbyManager,
    LobbyPlayer,
)
from cardy.networking.router import (
    ErrorNotifier,
    GameOverNotifier,
    GameSessionRouter,
    StateNotifier,
)
from cardy.networking.serializer import (
    serialize_card,
    serialize_game_over,
    serialize_state_for_player,
    serialize_state_per_player,
)
from cardy.networking.server import (
    CardyServer,
    ClientConnection,
    DisconnectHandler,
    MessageHandler,
    ServerConfig,
)
from cardy.networking.shutdown import GameOverCoordinator, ShutdownMode

__all__ = [
    "CardyClient",
    "CardyServer",
    "ClientConnection",
    "ClientError",
    "ClientValidationError",
    "ConnectionClosedError",
    "DisconnectCoordinator",
    "DisconnectHandler",
    "ErrorNotifier",
    "ErrorPayload",
    "ErrorResponder",
    "GameOverCoordinator",
    "GameOverNotifier",
    "GameSessionRouter",
    "LobbyError",
    "LobbyManager",
    "LobbyPlayer",
    "MessageHandler",
    "ServerConfig",
    "ShutdownMode",
    "StateBroadcaster",
    "StateNotifier",
    "format_error",
    "sanitize_error_code",
    "sanitize_error_message",
    "serialize_card",
    "serialize_game_over",
    "serialize_state_for_player",
    "serialize_state_per_player",
]

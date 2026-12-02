"""Windows console UI package for cardy (Epic #29, Issues #30-#33)."""

from cardy.ui.app import (
    CardyConsoleApp,
    ConsoleAppResult,
    InputFn,
    OutputFn,
    run_app,
)
from cardy.ui.events import (
    GameSessionUIResult,
    TableEventController,
    run_table_session,
)
from cardy.ui.lobby_screen import (
    LobbyScreenResult,
    format_lobby_screen,
    render_lobby_screen,
    run_lobby_screen,
)
from cardy.ui.start_screen import (
    EngineFactory,
    StartScreenError,
    StartScreenResult,
    host_game,
    join_game,
    run_start_screen,
)
from cardy.ui.table_screen import (
    extract_hand_card_ids,
    format_error_notice,
    format_game_over_notice,
    format_table_screen,
    is_local_players_turn,
    render_table_screen,
    resolve_card_selection,
)

__all__ = [
    "CardyConsoleApp",
    "ConsoleAppResult",
    "EngineFactory",
    "GameSessionUIResult",
    "InputFn",
    "LobbyScreenResult",
    "OutputFn",
    "StartScreenError",
    "StartScreenResult",
    "TableEventController",
    "extract_hand_card_ids",
    "format_error_notice",
    "format_game_over_notice",
    "format_lobby_screen",
    "format_table_screen",
    "host_game",
    "is_local_players_turn",
    "join_game",
    "render_lobby_screen",
    "render_table_screen",
    "resolve_card_selection",
    "run_app",
    "run_lobby_screen",
    "run_start_screen",
    "run_table_session",
]

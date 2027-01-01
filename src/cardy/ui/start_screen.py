"""Windows console Start Screen for hosting or joining a cardy game (Issue #30)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import secrets
from typing import Any, Literal

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GameEngineProtocol
from cardy.contracts.errors import InvalidConfigError
from cardy.networking.client import CardyClient, ClientError
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer, ServerConfig
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import WireMessage

EngineFactory = Callable[[GameConfig], GameEngineProtocol]
InputFn = Callable[[str], str]
OutputFn = Callable[[str], Any]

_BACK_COMMANDS = frozenset({"back", "cancel"})
_HOST_CHOICES = frozenset({"1", "h", "host"})
_JOIN_CHOICES = frozenset({"2", "j", "join"})
_QUIT_CHOICES = frozenset({"3", "q", "quit", "exit"})


class StartScreenError(Exception):
    """Raised when start screen hosting or joining fails."""


@dataclass(slots=True)
class StartScreenResult:
    """Session objects and metadata returned after hosting or joining a game."""

    mode: Literal["host", "join"]
    client: CardyClient
    username: str
    host: str
    port: int
    server: CardyServer | None = None
    router: GameSessionRouter | None = None
    lobby: LobbyManager | None = None
    config: GameConfig | None = None


def _strip_matching_quotes(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        return cleaned[1:-1].strip()
    return cleaned


def _is_back_command(raw: str) -> bool:
    return raw.strip().lower() in _BACK_COMMANDS


def _parse_port(raw: str, *, allow_zero: bool) -> int:
    cleaned = raw.strip()
    min_port = 0 if allow_zero else 1
    if not cleaned.isascii() or not cleaned.isdigit():
        raise ValueError(
            f"Port must be an integer between {min_port} and 65535, got {raw!r}."
        )
    port = int(cleaned)
    if port < min_port or port > 65535:
        raise ValueError(
            f"Port must be between {min_port} and 65535, got {port}."
        )
    return port


def _validate_bind_port(port: Any) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
        raise ValueError(
            f"bind_port must be an integer between 0 and 65535, got {port!r}."
        )
    return port


def _validate_shutdown_mode(mode: ShutdownMode | str) -> ShutdownMode:
    if isinstance(mode, ShutdownMode):
        return mode
    if isinstance(mode, str):
        try:
            return ShutdownMode(mode)
        except ValueError as exc:
            raise ValueError(f"Unsupported ShutdownMode: {mode!r}.") from exc
    raise ValueError(
        f"shutdown_mode must be a ShutdownMode or valid string, got {type(mode).__name__}."
    )


def _resolve_connect_host(bind_host: str) -> str:
    if bind_host in ("0.0.0.0", "::", ""):
        return "127.0.0.1"
    return bind_host


def _start_host_session(
    config: GameConfig,
    username: str,
    *,
    engine_factory: EngineFactory | None,
    bind_host: str = "127.0.0.1",
    bind_port: int = 0,
    host_token: str | None = None,
    shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
    socket_timeout: float = 0.25,
    connect_timeout: float = 5.0,
    on_server_started: Callable[[str, int, str, int], None] | None = None,
    on_message: Callable[[WireMessage], None] | None = None,
    on_disconnect: Callable[[Exception | None], None] | None = None,
) -> StartScreenResult:
    if engine_factory is None:
        raise StartScreenError(
            "Hosting a game requires a GameEngineProtocol engine_factory "
            "(Core Engine #2-#15 is decoupled/external)."
        )
    if not callable(engine_factory):
        raise StartScreenError("engine_factory must be callable.")

    if not isinstance(username, str) or not username.strip():
        raise ValueError("Username must be a non-empty string.")
    clean_username = username.strip()

    if not isinstance(bind_host, str) or not bind_host.strip():
        raise ValueError("bind_host must be a non-empty string.")
    clean_bind_host = bind_host.strip()

    clean_bind_port = _validate_bind_port(bind_port)
    resolved_shutdown_mode = _validate_shutdown_mode(shutdown_mode)

    if host_token is not None and (not isinstance(host_token, str) or not host_token):
        raise ValueError("host_token must be a non-empty string or None.")
    resolved_host_token = (
        host_token if host_token is not None else secrets.token_urlsafe(16)
    )

    engine = engine_factory(config)
    lobby = LobbyManager(config, host_token=resolved_host_token)
    server = CardyServer(
        ServerConfig(
            host=clean_bind_host,
            port=clean_bind_port,
            socket_timeout=socket_timeout,
            host_token=resolved_host_token,
        )
    )
    router = GameSessionRouter(
        server=server,
        engine=engine,
        lobby=lobby,
        shutdown_mode=resolved_shutdown_mode,
    )

    server.start()
    client = CardyClient(on_message=on_message, on_disconnect=on_disconnect)
    try:
        bound_port = server.port
        connect_host = _resolve_connect_host(clean_bind_host)

        client.connect(
            host=connect_host,
            port=bound_port,
            username=clean_username,
            host_token=resolved_host_token,
            timeout=connect_timeout,
        )

        if on_server_started is not None:
            on_server_started(clean_bind_host, bound_port, connect_host, bound_port)
    except BaseException:
        client.close()
        server.stop()
        raise

    return StartScreenResult(
        mode="host",
        client=client,
        username=client.username or clean_username,
        host=connect_host,
        port=bound_port,
        server=server,
        router=router,
        lobby=lobby,
        config=config,
    )


def host_game(
    config_path: str | Path,
    username: str,
    *,
    engine_factory: EngineFactory | None = None,
    bind_host: str = "127.0.0.1",
    bind_port: int = 0,
    host_token: str | None = None,
    shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
    socket_timeout: float = 0.25,
    connect_timeout: float = 5.0,
    on_message: Callable[[WireMessage], None] | None = None,
    on_disconnect: Callable[[Exception | None], None] | None = None,
) -> StartScreenResult:
    """Load a JSON config, launch a local server/router, and connect as host."""
    if engine_factory is None:
        raise StartScreenError(
            "Hosting a game requires a GameEngineProtocol engine_factory "
            "(Core Engine #2-#15 is decoupled/external)."
        )
    if not callable(engine_factory):
        raise StartScreenError("engine_factory must be callable.")

    config = GameConfig.from_json_file(config_path)
    return _start_host_session(
        config=config,
        username=username,
        engine_factory=engine_factory,
        bind_host=bind_host,
        bind_port=bind_port,
        host_token=host_token,
        shutdown_mode=shutdown_mode,
        socket_timeout=socket_timeout,
        connect_timeout=connect_timeout,
        on_message=on_message,
        on_disconnect=on_disconnect,
    )


def join_game(
    host: str,
    port: int,
    username: str,
    *,
    connect_timeout: float = 5.0,
    on_message: Callable[[WireMessage], None] | None = None,
    on_disconnect: Callable[[Exception | None], None] | None = None,
) -> StartScreenResult:
    """Connect to an existing cardy server as a player and return the session result."""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("Host must be a non-empty string.")
    clean_host = host.strip()

    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Port must be an integer between 1 and 65535, got {port!r}.")

    if not isinstance(username, str) or not username.strip():
        raise ValueError("Username must be a non-empty string.")
    clean_username = username.strip()

    client = CardyClient(on_message=on_message, on_disconnect=on_disconnect)
    try:
        client.connect(
            host=clean_host,
            port=port,
            username=clean_username,
            timeout=connect_timeout,
        )
    except BaseException:
        client.close()
        raise

    return StartScreenResult(
        mode="join",
        client=client,
        username=client.username or clean_username,
        host=clean_host,
        port=port,
    )


def _prompt_config(
    input_fn: InputFn,
    output_fn: OutputFn,
) -> GameConfig | None:
    while True:
        raw_path = input_fn("Enter game config JSON file path (or 'back' to return): ")
        if _is_back_command(raw_path):
            return None
        cleaned_path = _strip_matching_quotes(raw_path)
        if not cleaned_path:
            output_fn("Error: Config file path cannot be empty.")
            continue
        try:
            config = GameConfig.from_json_file(cleaned_path)
        except (InvalidConfigError, OSError) as exc:
            output_fn(f"Error loading config: {exc}")
            continue
        output_fn(
            f"Loaded config '{config.game_name}' "
            f"(players: {config.min_players}-{config.max_players}, "
            f"deck: {config.deck_size}, hand: {config.initial_hand_size})."
        )
        return config


def _prompt_non_empty(
    prompt: str,
    empty_error: str,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> str | None:
    while True:
        raw = input_fn(prompt)
        if _is_back_command(raw):
            return None
        cleaned = raw.strip()
        if not cleaned:
            output_fn(empty_error)
            continue
        return cleaned


def _run_host_flow(
    *,
    engine_factory: EngineFactory | None,
    shutdown_mode: ShutdownMode,
    default_bind_host: str,
    default_bind_port: int,
    host_token: str | None,
    socket_timeout: float,
    connect_timeout: float,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> StartScreenResult | None:
    if engine_factory is None:
        output_fn(
            "Error: Hosting a game requires a GameEngineProtocol engine_factory "
            "(Core Engine #2-#15 is decoupled/external)."
        )
        return None
    if not callable(engine_factory):
        output_fn("Error: Provided engine_factory is not callable.")
        return None

    config = _prompt_config(input_fn, output_fn)
    if config is None:
        return None

    username = _prompt_non_empty(
        "Enter host username (or 'back' to return): ",
        "Error: Username cannot be empty.",
        input_fn,
        output_fn,
    )
    if username is None:
        return None

    while True:
        raw_bind_host = input_fn(
            f"Enter bind host [{default_bind_host}] (or 'back' to return): "
        )
        if _is_back_command(raw_bind_host):
            return None
        bind_host = raw_bind_host.strip() or default_bind_host

        bind_port: int | None = None
        while True:
            raw_bind_port = input_fn(
                f"Enter bind port [{default_bind_port} for auto] (or 'back' to return): "
            )
            if _is_back_command(raw_bind_port):
                return None
            cleaned_port = raw_bind_port.strip()
            if not cleaned_port:
                bind_port = default_bind_port
                break
            try:
                bind_port = _parse_port(cleaned_port, allow_zero=True)
                break
            except ValueError as exc:
                output_fn(f"Error: {exc}")

        def _announce_server(
            b_host: str, b_port: int, c_host: str, c_port: int
        ) -> None:
            output_fn(
                f"Server listening on {b_host}:{b_port} "
                f"(join address: {c_host}:{c_port})."
            )

        try:
            return _start_host_session(
                config=config,
                username=username,
                engine_factory=engine_factory,
                bind_host=bind_host,
                bind_port=bind_port,
                host_token=host_token,
                shutdown_mode=shutdown_mode,
                socket_timeout=socket_timeout,
                connect_timeout=connect_timeout,
                on_server_started=_announce_server,
            )
        except (
            StartScreenError,
            ClientError,
            InvalidConfigError,
            ValueError,
            OSError,
        ) as exc:
            output_fn(f"Error starting host session: {exc}")


def _run_join_flow(
    *,
    default_join_host: str | None,
    connect_timeout: float,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> StartScreenResult | None:
    while True:
        if default_join_host:
            host_prompt = (
                f"Enter server IP/host [{default_join_host}] (or 'back' to return): "
            )
        else:
            host_prompt = "Enter server IP/host (or 'back' to return): "

        raw_host = input_fn(host_prompt)
        if _is_back_command(raw_host):
            return None
        server_host = raw_host.strip() or (default_join_host or "")
        if not server_host:
            output_fn("Error: Server IP/host cannot be empty.")
            continue

        server_port: int | None = None
        while True:
            raw_port = input_fn("Enter server port (1-65535, or 'back' to return): ")
            if _is_back_command(raw_port):
                return None
            try:
                server_port = _parse_port(raw_port, allow_zero=False)
                break
            except ValueError as exc:
                output_fn(f"Error: {exc}")

        username = _prompt_non_empty(
            "Enter username (or 'back' to return): ",
            "Error: Username cannot be empty.",
            input_fn,
            output_fn,
        )
        if username is None:
            return None

        try:
            result = join_game(
                host=server_host,
                port=server_port,
                username=username,
                connect_timeout=connect_timeout,
            )
        except (ClientError, ValueError, OSError) as exc:
            output_fn(f"Error joining {server_host}:{server_port}: {exc}")
            continue

        output_fn(
            f"Connected to {result.host}:{result.port} as '{result.username}'."
        )
        return result


def run_start_screen(
    *,
    engine_factory: EngineFactory | None = None,
    shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
    default_bind_host: str = "127.0.0.1",
    default_bind_port: int = 0,
    default_join_host: str | None = None,
    host_token: str | None = None,
    socket_timeout: float = 0.25,
    connect_timeout: float = 5.0,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
) -> StartScreenResult | None:
    """Run the interactive Windows console Start Screen for hosting or joining a game."""
    if not isinstance(default_bind_host, str) or not default_bind_host.strip():
        raise ValueError("default_bind_host must be a non-empty string.")
    clean_default_bind_host = default_bind_host.strip()
    clean_default_bind_port = _validate_bind_port(default_bind_port)
    resolved_shutdown_mode = _validate_shutdown_mode(shutdown_mode)

    clean_default_join_host: str | None = None
    if default_join_host is not None:
        if not isinstance(default_join_host, str) or not default_join_host.strip():
            raise ValueError("default_join_host must be a non-empty string or None.")
        clean_default_join_host = default_join_host.strip()

    try:
        while True:
            output_fn("=== Cardy Start Screen ===")
            output_fn("1. Host a game")
            output_fn("2. Join a game")
            output_fn("3. Quit")

            raw_choice = input_fn("Select an option (1/2/3): ")
            choice = raw_choice.strip().lower()

            if choice in _QUIT_CHOICES:
                output_fn("Goodbye!")
                return None

            if choice in _HOST_CHOICES:
                result = _run_host_flow(
                    engine_factory=engine_factory,
                    shutdown_mode=resolved_shutdown_mode,
                    default_bind_host=clean_default_bind_host,
                    default_bind_port=clean_default_bind_port,
                    host_token=host_token,
                    socket_timeout=socket_timeout,
                    connect_timeout=connect_timeout,
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
                if result is not None:
                    return result
                continue

            if choice in _JOIN_CHOICES:
                result = _run_join_flow(
                    default_join_host=clean_default_join_host,
                    connect_timeout=connect_timeout,
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
                if result is not None:
                    return result
                continue

            output_fn("Invalid choice. Please enter 1 (Host), 2 (Join), or 3 (Quit).")
    except (EOFError, KeyboardInterrupt):
        output_fn("\nExiting Cardy.")
        return None


__all__ = [
    "EngineFactory",
    "InputFn",
    "OutputFn",
    "StartScreenError",
    "StartScreenResult",
    "host_game",
    "join_game",
    "run_start_screen",
]

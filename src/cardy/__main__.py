"""CLI entrypoint for launching the Windows console Cardy UI (``python -m cardy``)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import importlib
import os

from cardy.networking.shutdown import ShutdownMode
from cardy.ui.app import InputFn, OutputFn, run_app
from cardy.ui.start_screen import EngineFactory

DEFAULT_ENGINE_FACTORY = "cardy.engine.adapter:make_engine"


def _load_engine_factory(spec: str) -> EngineFactory:
    """Resolve a ``module.path:callable`` factory specification via ``importlib``."""
    cleaned = spec.strip()
    if ":" not in cleaned:
        raise ValueError(
            "Engine factory spec must use 'module.path:callable' format."
        )
    module_name, attr_path = cleaned.split(":", 1)
    module_name = module_name.strip()
    attr_path = attr_path.strip()
    if not module_name or not attr_path:
        raise ValueError(
            "Engine factory spec must have non-empty module and attribute names."
        )

    target: object = importlib.import_module(module_name)
    for part in attr_path.split("."):
        if not part:
            raise ValueError(
                f"Invalid attribute path {attr_path!r} in engine factory spec."
            )
        target = getattr(target, part)

    if not callable(target):
        raise TypeError(f"Resolved engine factory {cleaned!r} is not callable.")

    return target  # type: ignore[return-value]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m cardy",
        description=(
            "Launch the Cardy client/host UI, in the console or in a browser. "
            "Core Engine implementations are decoupled behind GameEngineProtocol "
            "and can be injected via --engine-factory or CARDY_ENGINE_FACTORY."
        ),
    )
    parser.add_argument(
        "--ui",
        default="console",
        choices=["console", "web"],
        help="User interface to start (default: console).",
    )
    parser.add_argument(
        "--web-port",
        type=int,
        default=0,
        help="Local port of the web UI; 0 for any free port (default: 0).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open a browser for the web UI.",
    )
    parser.add_argument(
        "--engine-factory",
        default=None,
        help=(
            "Optional engine factory in 'module.path:callable' format "
            "(falls back to CARDY_ENGINE_FACTORY, then "
            f"{DEFAULT_ENGINE_FACTORY})."
        ),
    )
    parser.add_argument(
        "--bind-host",
        default="127.0.0.1",
        help="Default host/IP to bind when hosting a game (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--bind-port",
        type=int,
        default=0,
        help="Default TCP port to bind when hosting a game; 0 for auto (default: 0).",
    )
    parser.add_argument(
        "--join-host",
        default=None,
        help="Default server host/IP shown when joining a game.",
    )
    parser.add_argument(
        "--shutdown-mode",
        default=ShutdownMode.CLOSE.value,
        choices=[mode.value for mode in ShutdownMode],
        help="Host server shutdown mode on GAME_OVER (default: CLOSE).",
    )
    parser.add_argument(
        "--socket-timeout",
        type=float,
        default=0.25,
        help="Server socket accept/read timeout in seconds (default: 0.25).",
    )
    parser.add_argument(
        "--connect-timeout",
        type=float,
        default=5.0,
        help="Client TCP connect/handshake timeout in seconds (default: 5.0).",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=0.25,
        help="Lobby receive poll timeout in seconds (default: 0.25).",
    )
    parser.add_argument(
        "--receive-timeout",
        type=float,
        default=0.5,
        help="Table event receive timeout in seconds (default: 0.5).",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
    engine_factory: EngineFactory | None = None,
) -> int:
    """Parse CLI options, resolve optional engine factory, and run the chosen UI."""
    if not callable(input_fn):
        raise TypeError("input_fn must be callable.")
    if not callable(output_fn):
        raise TypeError("output_fn must be callable.")

    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    resolved_factory: EngineFactory | None = engine_factory
    factory_spec: str | None = args.engine_factory
    if factory_spec is None and resolved_factory is None:
        env_spec = os.environ.get("CARDY_ENGINE_FACTORY", "").strip()
        factory_spec = env_spec if env_spec else DEFAULT_ENGINE_FACTORY

    if factory_spec is not None:
        try:
            resolved_factory = _load_engine_factory(factory_spec)
        except (ValueError, TypeError, ImportError, AttributeError) as exc:
            output_fn(f"Error loading engine factory {factory_spec!r}: {exc}")
            return 2
    elif resolved_factory is not None and not callable(resolved_factory):
        output_fn("Error: Provided engine_factory is not callable.")
        return 2

    if args.ui == "web":
        try:
            # Imported here: the console must work without the web packages.
            from cardy.ui.web import run_web_app
        except ImportError as exc:
            output_fn(
                f'The web UI needs extra packages: pip install -e ".[web]" ({exc})'
            )
            return 2
        try:
            return run_web_app(
                engine_factory=resolved_factory,
                shutdown_mode=args.shutdown_mode,
                default_bind_host=args.bind_host,
                default_bind_port=args.bind_port,
                default_join_host=args.join_host,
                socket_timeout=args.socket_timeout,
                connect_timeout=args.connect_timeout,
                web_port=args.web_port,
                open_browser=not args.no_browser,
                output_fn=output_fn,
            )
        except (ValueError, TypeError) as exc:
            output_fn(f"Error: {exc}")
            return 2

    try:
        result = run_app(
            engine_factory=resolved_factory,
            shutdown_mode=args.shutdown_mode,
            default_bind_host=args.bind_host,
            default_bind_port=args.bind_port,
            default_join_host=args.join_host,
            socket_timeout=args.socket_timeout,
            connect_timeout=args.connect_timeout,
            poll_timeout=args.poll_timeout,
            receive_timeout=args.receive_timeout,
            input_fn=input_fn,
            output_fn=output_fn,
        )
    except (ValueError, TypeError) as exc:
        output_fn(f"Error: {exc}")
        return 2

    if result.disconnected and result.game_over is None and not result.quit_requested:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

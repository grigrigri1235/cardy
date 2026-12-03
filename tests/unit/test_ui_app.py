"""Unit tests for console app coordinator, UI exports, and CLI entrypoint (Epic #29)."""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import cardy.__main__ as cardy_main
import cardy.ui as cardy_ui
from cardy.networking.shutdown import ShutdownMode
from cardy.ui import app as ui_app
from cardy.ui.app import CardyConsoleApp, ConsoleAppResult, run_app
from cardy.ui.events import GameSessionUIResult
from cardy.ui.lobby_screen import LobbyScreenResult
from cardy.ui.start_screen import StartScreenResult
from tests.doubles.fake_engine import FakeGameEngine


def _make_scripted_io(
    responses: list[str | BaseException],
) -> tuple[Callable[[str], str], list[str], list[str]]:
    iterator = iter(responses)
    prompts: list[str] = []
    outputs: list[str] = []

    def _input(prompt: str = "") -> str:
        prompts.append(prompt)
        try:
            item = next(iterator)
        except StopIteration as exc:
            raise AssertionError(
                f"Unexpected extra prompt {prompt!r}; outputs={outputs!r}"
            ) from exc
        if isinstance(item, BaseException):
            raise item
        return item

    def _output(text: str = "") -> None:
        outputs.append(str(text))

    return _input, outputs, prompts


class _FakeClient:
    def __init__(
        self,
        *,
        player_id: str | None = "player-1",
        username: str | None = "Alice",
    ) -> None:
        self.player_id = player_id
        self.username = username
        self.closed = False
        self.close_calls = 0

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


class _FakeServer:
    def __init__(self, *, is_running: bool = True) -> None:
        self.is_running = is_running
        self.stop_calls = 0

    def stop(self) -> None:
        self.stop_calls += 1
        self.is_running = False


class _FakeCoordinator:
    def __init__(
        self,
        *,
        handled: bool = True,
        mode: ShutdownMode = ShutdownMode.CLOSE,
    ) -> None:
        self.handled = handled
        self.mode = mode
        self.wait_timeouts: list[float] = []

    def wait_for_shutdown(self, timeout: float = 5.0) -> bool:
        self.wait_timeouts.append(timeout)
        return True


class _FakeRouter:
    def __init__(self, coord: _FakeCoordinator | None) -> None:
        self.game_over_coordinator = coord


def test_epic_29_modules_respect_r5_decoupling_and_windows_constraints() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    targets = [
        repo_root / "src" / "cardy" / "ui" / "app.py",
        repo_root / "src" / "cardy" / "ui" / "__init__.py",
        repo_root / "src" / "cardy" / "__main__.py",
    ]
    forbidden_prefixes = ("tests", "tkinter", "pygame", "readline", "select")

    for module_path in targets:
        source = module_path.read_text(encoding="utf-8")
        tree = ast.parse(source)

        imported_modules: set[str] = set()
        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.add(node.module)
                for alias in node.names:
                    imported_names.add(alias.name)

        for mod in imported_modules:
            assert not any(
                mod == prefix or mod.startswith(f"{prefix}.")
                for prefix in forbidden_prefixes
            ), f"Forbidden module imported in {module_path.name}: {mod}"
        assert "FakeGameEngine" not in imported_names
        assert "FakeGameEngine" not in source


def test_ui_init_exports_public_apis() -> None:
    expected = {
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
    }
    assert set(cardy_ui.__all__) == expected
    for symbol in expected:
        assert hasattr(cardy_ui, symbol)

    assert cardy_ui.CardyConsoleApp is CardyConsoleApp
    assert cardy_ui.ConsoleAppResult is ConsoleAppResult
    assert cardy_ui.run_app is run_app


def test_app_validates_arguments_upfront(monkeypatch: pytest.MonkeyPatch) -> None:
    start_called = False

    def _unexpected_start(**_kwargs: Any) -> None:
        nonlocal start_called
        start_called = True

    monkeypatch.setattr(ui_app, "run_start_screen", _unexpected_start)

    with pytest.raises(TypeError, match="input_fn"):
        CardyConsoleApp(input_fn="not-callable")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="output_fn"):
        CardyConsoleApp(output_fn=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="poll_timeout"):
        run_app(poll_timeout=0)
    with pytest.raises(ValueError, match="poll_timeout"):
        run_app(poll_timeout=True)
    with pytest.raises(ValueError, match="poll_timeout"):
        run_app(poll_timeout=float("nan"))
    with pytest.raises(ValueError, match="receive_timeout"):
        run_app(receive_timeout=-0.5)
    with pytest.raises(ValueError, match="socket_timeout"):
        run_app(socket_timeout=0.0)
    with pytest.raises(ValueError, match="connect_timeout"):
        run_app(connect_timeout=float("inf"))

    assert start_called is False


def test_run_app_start_screen_quit_returns_clean_result() -> None:
    input_fn, outputs, _prompts = _make_scripted_io(["3"])

    result = run_app(input_fn=input_fn, output_fn=outputs.append)

    assert result == ConsoleAppResult(quit_requested=True)
    assert any("Goodbye" in line for line in outputs)


def test_run_app_lobby_quit_skips_table_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeClient(player_id="player-1", username="Alice")
    fake_server = _FakeServer(is_running=True)
    fake_coord = _FakeCoordinator(handled=False, mode=ShutdownMode.CLOSE)
    start_res = StartScreenResult(
        mode="host",
        client=fake_client,  # type: ignore[arg-type]
        username="Alice",
        host="127.0.0.1",
        port=12345,
        server=fake_server,  # type: ignore[arg-type]
        router=_FakeRouter(fake_coord),  # type: ignore[arg-type]
    )
    table_called = False

    monkeypatch.setattr(ui_app, "run_start_screen", lambda **_kw: start_res)
    monkeypatch.setattr(
        ui_app,
        "run_lobby_screen",
        lambda *_a, **_kw: LobbyScreenResult(started=False, quit_requested=True),
    )

    def _unexpected_table(*_a: Any, **_kw: Any) -> GameSessionUIResult:
        nonlocal table_called
        table_called = True
        return GameSessionUIResult()

    monkeypatch.setattr(ui_app, "run_table_session", _unexpected_table)

    result = run_app(input_fn=lambda _p: "", output_fn=lambda _s: None)

    assert table_called is False
    assert result.started is False
    assert result.quit_requested is True
    assert result.mode == "host"
    assert result.player_id == "player-1"
    assert result.username == "Alice"
    assert result.table_result is None
    assert fake_client.close_calls == 1
    assert fake_coord.wait_timeouts == []
    assert fake_server.stop_calls == 1
    assert fake_server.is_running is False


def test_run_app_lobby_game_over_skips_table_without_duplicate_banner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeClient(player_id="player-2", username="Bob")
    start_res = StartScreenResult(
        mode="join",
        client=fake_client,  # type: ignore[arg-type]
        username="Bob",
        host="127.0.0.1",
        port=23456,
    )
    outputs: list[str] = []
    go_payload = {
        "phase": "FINISHED",
        "reason": "lobby_closed",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }
    table_called = False

    monkeypatch.setattr(ui_app, "run_start_screen", lambda **_kw: start_res)

    def _fake_lobby(
        _client: Any, *, output_fn: Any, **_kw: Any
    ) -> LobbyScreenResult:
        output_fn("================== GAME OVER ==================")
        return LobbyScreenResult(started=False, game_over=go_payload)

    def _unexpected_table(*_a: Any, **_kw: Any) -> GameSessionUIResult:
        nonlocal table_called
        table_called = True
        return GameSessionUIResult()

    monkeypatch.setattr(ui_app, "run_lobby_screen", _fake_lobby)
    monkeypatch.setattr(ui_app, "run_table_session", _unexpected_table)

    result = run_app(input_fn=lambda _p: "", output_fn=outputs.append)

    assert table_called is False
    assert result.started is False
    assert result.game_over == go_payload
    assert result.table_result is None
    assert outputs.count("================== GAME OVER ==================") == 1
    assert fake_client.close_calls == 1


def test_run_app_table_session_waits_for_shutdown_and_handles_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeClient(player_id="player-1", username="Alice")
    fake_server = _FakeServer(is_running=True)
    fake_coord = _FakeCoordinator(handled=True, mode=ShutdownMode.CLOSE)

    def _wait_and_stop(timeout: float = 5.0) -> bool:
        fake_coord.wait_timeouts.append(timeout)
        fake_server.is_running = False
        return True

    fake_coord.wait_for_shutdown = _wait_and_stop  # type: ignore[method-assign]
    start_res = StartScreenResult(
        mode="host",
        client=fake_client,  # type: ignore[arg-type]
        username="Alice",
        host="127.0.0.1",
        port=34567,
        server=fake_server,  # type: ignore[arg-type]
        router=_FakeRouter(fake_coord),  # type: ignore[arg-type]
    )
    initial_state = {"phase": "PLAYING", "active_player_id": "player-1"}
    go_payload = {
        "phase": "FINISHED",
        "reason": "empty_hand",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }

    monkeypatch.setattr(ui_app, "run_start_screen", lambda **_kw: start_res)
    monkeypatch.setattr(
        ui_app,
        "run_lobby_screen",
        lambda *_a, **_kw: LobbyScreenResult(started=True, initial_state=initial_state),
    )

    captured_initial_state: list[Any] = []

    def _fake_table(_client: Any, **kw: Any) -> GameSessionUIResult:
        captured_initial_state.append(kw["initial_state"])
        return GameSessionUIResult(game_over=go_payload, last_state=initial_state)

    monkeypatch.setattr(ui_app, "run_table_session", _fake_table)

    result = run_app(input_fn=lambda _p: "", output_fn=lambda _s: None)

    assert captured_initial_state == [initial_state]
    assert result.started is True
    assert result.game_over == go_payload
    assert fake_client.close_calls == 1
    assert fake_coord.wait_timeouts == [2.0]
    assert fake_server.stop_calls == 0

    # Also verify cleanup executes if run_table_session raises an unexpected error
    fake_client_err = _FakeClient()
    fake_server_err = _FakeServer(is_running=True)
    start_err = StartScreenResult(
        mode="host",
        client=fake_client_err,  # type: ignore[arg-type]
        username="Alice",
        host="127.0.0.1",
        port=34568,
        server=fake_server_err,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(ui_app, "run_start_screen", lambda **_kw: start_err)
    monkeypatch.setattr(
        ui_app,
        "run_lobby_screen",
        lambda *_a, **_kw: LobbyScreenResult(started=True, initial_state=initial_state),
    )
    monkeypatch.setattr(
        ui_app,
        "run_table_session",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    with pytest.raises(RuntimeError, match="boom"):
        run_app(input_fn=lambda _p: "", output_fn=lambda _s: None)

    assert fake_client_err.close_calls == 1
    assert fake_server_err.stop_calls == 1


def test_main_cli_help_and_quit(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cardy_main.main(["--help"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "--engine-factory" in captured.out
    assert "CARDY_ENGINE_FACTORY" in captured.out

    input_fn, outputs, _prompts = _make_scripted_io(["3"])
    exit_code = cardy_main.main([], input_fn=input_fn, output_fn=outputs.append)
    assert exit_code == 0
    assert any("Goodbye" in line for line in outputs)


def test_main_engine_factory_resolution_and_env_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_calls: list[dict[str, Any]] = []

    def _fake_run_app(**kwargs: Any) -> ConsoleAppResult:
        captured_calls.append(kwargs)
        return ConsoleAppResult(quit_requested=True)

    monkeypatch.setattr(cardy_main, "run_app", _fake_run_app)

    # 1. Explicit --engine-factory overrides env var
    monkeypatch.setenv("CARDY_ENGINE_FACTORY", "nonexistent.module:Nope")
    rc = cardy_main.main(
        [
            "--engine-factory",
            "tests.doubles.fake_engine:FakeGameEngine",
            "--bind-host",
            "0.0.0.0",
            "--bind-port",
            "4500",
            "--join-host",
            "10.0.0.5",
            "--shutdown-mode",
            "KEEP_OPEN",
            "--socket-timeout",
            "0.1",
            "--connect-timeout",
            "2.0",
            "--poll-timeout",
            "0.2",
            "--receive-timeout",
            "0.3",
        ],
        input_fn=lambda _p: "3",
        output_fn=lambda _s: None,
    )
    assert rc == 0
    assert captured_calls[-1]["engine_factory"] is FakeGameEngine
    assert captured_calls[-1]["default_bind_host"] == "0.0.0.0"
    assert captured_calls[-1]["default_bind_port"] == 4500
    assert captured_calls[-1]["default_join_host"] == "10.0.0.5"
    assert captured_calls[-1]["shutdown_mode"] == "KEEP_OPEN"
    assert captured_calls[-1]["socket_timeout"] == 0.1
    assert captured_calls[-1]["connect_timeout"] == 2.0
    assert captured_calls[-1]["poll_timeout"] == 0.2
    assert captured_calls[-1]["receive_timeout"] == 0.3

    # 2. CARDY_ENGINE_FACTORY fallback when flag omitted and engine_factory=None
    monkeypatch.setenv(
        "CARDY_ENGINE_FACTORY", "tests.doubles.fake_engine:FakeGameEngine"
    )
    rc_env = cardy_main.main([], input_fn=lambda _p: "3", output_fn=lambda _s: None)
    assert rc_env == 0
    assert captured_calls[-1]["engine_factory"] is FakeGameEngine

    # 3. Direct engine_factory kwarg takes precedence over env var
    custom_factory = lambda cfg: FakeGameEngine(config=cfg)  # noqa: E731
    rc_kw = cardy_main.main(
        [],
        input_fn=lambda _p: "3",
        output_fn=lambda _s: None,
        engine_factory=custom_factory,
    )
    assert rc_kw == 0
    assert captured_calls[-1]["engine_factory"] is custom_factory

    # 4. Default engine factory is cardy.engine.adapter:make_engine when unset
    from cardy.engine.adapter import make_engine

    monkeypatch.delenv("CARDY_ENGINE_FACTORY", raising=False)
    rc_default = cardy_main.main([], input_fn=lambda _p: "3", output_fn=lambda _s: None)
    assert rc_default == 0
    assert captured_calls[-1]["engine_factory"] is make_engine


@pytest.mark.parametrize(
    "bad_spec",
    [
        "",
        "no_colon",
        ":FakeGameEngine",
        "tests.doubles.fake_engine:",
        "tests.doubles.fake_engine:.FakeGameEngine",
        "nonexistent.cardy_mod:Factory",
        "tests.doubles.fake_engine:DoesNotExist",
        "cardy:__version__",  # string, not callable
    ],
)
def test_main_invalid_engine_factory_returns_exit_code_2(
    bad_spec: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs: list[str] = []
    monkeypatch.delenv("CARDY_ENGINE_FACTORY", raising=False)

    rc = cardy_main.main(
        ["--engine-factory", bad_spec],
        input_fn=lambda _p: "3",
        output_fn=outputs.append,
    )

    assert rc == 2
    assert any("Error loading engine factory" in line for line in outputs)


def test_main_exit_codes_for_disconnect_and_invalid_cli_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outputs: list[str] = []
    rc_bad_timeout = cardy_main.main(
        ["--poll-timeout", "0"],
        input_fn=lambda _p: "3",
        output_fn=outputs.append,
    )
    assert rc_bad_timeout == 2
    assert any("Error:" in line for line in outputs)

    monkeypatch.setattr(
        cardy_main,
        "run_app",
        lambda **_kw: ConsoleAppResult(started=True, disconnected=True),
    )
    assert (
        cardy_main.main([], input_fn=lambda _p: "", output_fn=lambda _s: None) == 1
    )

    # Disconnect accompanied by GAME_OVER is an expected shutdown -> exit 0
    monkeypatch.setattr(
        cardy_main,
        "run_app",
        lambda **_kw: ConsoleAppResult(
            started=True,
            disconnected=True,
            game_over={"phase": "FINISHED"},
        ),
    )
    assert (
        cardy_main.main([], input_fn=lambda _p: "", output_fn=lambda _s: None) == 0
    )

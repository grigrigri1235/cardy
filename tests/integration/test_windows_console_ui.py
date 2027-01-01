"""Real localhost TCP integration tests for the Windows Console UI (Epic #29)."""

from __future__ import annotations

import ast
from collections.abc import Callable
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GameAction, GamePhase
from cardy.contracts.errors import InvalidCardError
from cardy.networking.shutdown import ShutdownMode
from cardy.ui.app import ConsoleAppResult, run_app
from tests.doubles.fake_engine import FakeGameEngine

_JOIN_PORT_RE = re.compile(r"join address:\s*[^:\s]+:(\d+)")


def _write_config(
    tmp_path: Path,
    *,
    filename: str = "game_config.json",
    deck_size: int = 52,
    initial_hand_size: int = 2,
    min_players: int = 2,
    max_players: int = 4,
    game_name: str = "integration-cardy",
) -> Path:
    path = tmp_path / filename
    path.write_text(
        json.dumps(
            {
                "deck_size": deck_size,
                "initial_hand_size": initial_hand_size,
                "min_players": min_players,
                "max_players": max_players,
                "game_name": game_name,
            }
        ),
        encoding="utf-8",
    )
    return path


def _parse_join_port(line: str) -> int | None:
    match = _JOIN_PORT_RE.search(line)
    if match is None:
        return None
    return int(match.group(1))


def _active_cardy_threads() -> list[threading.Thread]:
    return [
        t
        for t in threading.enumerate()
        if t.is_alive() and t.name.startswith("cardy-")
    ]


def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 3.0,
    interval: float = 0.02,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_app_full_host_and_joiner_game_flow_to_game_over(tmp_path: Path) -> None:
    cfg_path = _write_config(tmp_path, min_players=2, initial_hand_size=2)

    port_ready = threading.Event()
    joiner_in_lobby = threading.Event()
    bound_port: dict[str, int] = {}

    host_outputs: list[str] = []
    join_outputs: list[str] = []
    host_prompts: list[str] = []
    join_prompts: list[str] = []
    results: dict[str, ConsoleAppResult] = {}
    errors: list[BaseException] = []

    host_responses = iter(["1", str(cfg_path), "Alice", "127.0.0.1", "0", "start", "1", "h2"])

    def _host_input(prompt: str = "") -> str:
        host_prompts.append(prompt)
        if prompt.startswith("Lobby command"):
            assert joiner_in_lobby.wait(timeout=5.0), "Timed out waiting for joiner in lobby"
        try:
            return next(host_responses)
        except StopIteration as exc:
            raise AssertionError(
                f"Unexpected extra host prompt {prompt!r}; outputs={host_outputs!r}"
            ) from exc

    def _host_output(text: str = "") -> None:
        line = str(text)
        host_outputs.append(line)
        parsed_port = _parse_join_port(line)
        if parsed_port is not None:
            bound_port["port"] = parsed_port
        if "Alice (player-1) [HOST] (you)" in line and "port" in bound_port:
            port_ready.set()

    def _join_input(prompt: str = "") -> str:
        join_prompts.append(prompt)
        idx = len(join_prompts)
        if idx == 1:
            return "2"
        if idx == 2:
            return "127.0.0.1"
        if idx == 3:
            return str(bound_port["port"])
        if idx == 4:
            return "Bob"
        if idx == 5:
            assert prompt.startswith("Select a card to play"), (
                f"Expected table turn prompt, got {prompt!r}"
            )
            return "j1"
        raise AssertionError(
            f"Unexpected joiner prompt #{idx} {prompt!r}; outputs={join_outputs!r}"
        )

    def _join_output(text: str = "") -> None:
        line = str(text)
        join_outputs.append(line)
        if "Bob (player-2)" in line and "Waiting for host to start..." in line:
            joiner_in_lobby.set()

    def _run_host() -> None:
        try:
            results["host"] = run_app(
                engine_factory=lambda cfg: FakeGameEngine(
                    config=cfg,
                    hands={"player-1": ["h1", "h2"], "player-2": ["j1", "j2"]},
                ),
                shutdown_mode=ShutdownMode.CLOSE,
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_host_input,
                output_fn=_host_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _run_join() -> None:
        try:
            assert port_ready.wait(timeout=5.0), "Timed out waiting for host port"
            results["join"] = run_app(
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_join_input,
                output_fn=_join_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_host = threading.Thread(target=_run_host, name="ui-e2e-host")
    t_join = threading.Thread(target=_run_join, name="ui-e2e-join")
    t_host.start()
    t_join.start()
    t_host.join(timeout=10.0)
    t_join.join(timeout=10.0)

    assert not t_host.is_alive()
    assert not t_join.is_alive()
    assert errors == []

    # Joiner prompted ONLY for start screen (4) + 1 active turn (0 in lobby, 0 out-of-turn)
    assert len(join_prompts) == 5

    host_joined_output = "\n".join(host_outputs)
    join_joined_output = "\n".join(join_outputs)

    assert "Server listening on" in host_joined_output
    assert "Alice (player-1) [HOST] (you)" in host_joined_output
    assert "Bob (player-2)" in host_joined_output
    assert "Start Game" in host_joined_output
    assert ">>> YOUR TURN <<<" in host_joined_output
    assert "YOU WIN! (Alice (player-1))" in host_joined_output
    assert "Reason: empty_hand" in host_joined_output

    assert "Start Game" not in join_joined_output
    assert "Waiting for host to start..." in join_joined_output
    assert "Not your turn — card selection is disabled" in join_joined_output
    assert "Table Pile: 1 card(s) | Top Card: h1" in join_joined_output
    assert "Winner is Alice (player-1)." in join_joined_output
    # The finished table, with the winning card, is drawn before the game over notice.
    for text in (host_joined_output, join_joined_output):
        before_notice = text.split("= GAME OVER =")[0]
        assert "Game finished - Winner: Alice (player-1)" in before_notice
        assert "Table Pile: 3 card(s) | Top Card: h2" in before_notice
        assert text.count("= GAME OVER =") == 1
    assert "  1. h1" not in join_joined_output
    assert "  2. h2" not in join_joined_output

    assert results["host"].started is True
    assert results["join"].started is True
    assert results["host"].game_over is not None
    assert results["host"].game_over["winner_username"] == "Alice"
    assert results["join"].game_over == results["host"].game_over
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_app_start_and_lobby_error_display_and_recovery(tmp_path: Path) -> None:
    missing_cfg = tmp_path / "missing.json"
    cfg_path = _write_config(tmp_path, min_players=2, initial_hand_size=1)

    port_ready = threading.Event()
    premature_start_rejected = threading.Event()
    joiner_in_lobby = threading.Event()
    bound_port: dict[str, int] = {}

    host_outputs: list[str] = []
    join_outputs: list[str] = []
    results: dict[str, ConsoleAppResult] = {}
    errors: list[BaseException] = []

    host_lobby_cmd_count = 0
    host_responses = iter(
        [
            "1",
            str(missing_cfg),
            str(cfg_path),
            "Alice",
            "127.0.0.1",
            "0",
            "start",  # premature start before Bob joins -> NOT_ENOUGH_PLAYERS
            "start",  # second start after Bob joins
            "1",      # play opening card to win
        ]
    )

    def _host_input(prompt: str = "") -> str:
        nonlocal host_lobby_cmd_count
        if prompt.startswith("Lobby command"):
            host_lobby_cmd_count += 1
            if host_lobby_cmd_count == 2:
                assert joiner_in_lobby.wait(timeout=5.0), "Timed out waiting for Bob in lobby"
        try:
            return next(host_responses)
        except StopIteration as exc:
            raise AssertionError(
                f"Unexpected extra host prompt {prompt!r}; outputs={host_outputs!r}"
            ) from exc

    def _host_output(text: str = "") -> None:
        line = str(text)
        host_outputs.append(line)
        parsed_port = _parse_join_port(line)
        if parsed_port is not None:
            bound_port["port"] = parsed_port
        if "Alice (player-1) [HOST] (you)" in line and "port" in bound_port:
            port_ready.set()
        if "NOT_ENOUGH_PLAYERS" in line:
            premature_start_rejected.set()

    join_step = 0

    def _join_input(prompt: str = "") -> str:
        nonlocal join_step
        join_step += 1
        if join_step == 1:
            assert premature_start_rejected.wait(timeout=5.0), (
                "Timed out waiting for premature start rejection"
            )
            return "2"
        if join_step == 2:
            return "127.0.0.1"
        if join_step == 3:
            return str(bound_port["port"])
        if join_step == 4:
            return "Alice"  # duplicate username -> server rejects cleanly
        if join_step == 5:
            return "127.0.0.1"
        if join_step == 6:
            return str(bound_port["port"])
        if join_step == 7:
            return "Bob"
        raise AssertionError(f"Unexpected joiner prompt #{join_step} {prompt!r}")

    def _join_output(text: str = "") -> None:
        line = str(text)
        join_outputs.append(line)
        if "Bob (player-2)" in line and "Waiting for host to start..." in line:
            joiner_in_lobby.set()

    def _run_host() -> None:
        try:
            results["host"] = run_app(
                engine_factory=lambda cfg: FakeGameEngine(config=cfg),
                shutdown_mode=ShutdownMode.CLOSE,
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_host_input,
                output_fn=_host_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _run_join() -> None:
        try:
            assert port_ready.wait(timeout=5.0), "Timed out waiting for host port"
            results["join"] = run_app(
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_join_input,
                output_fn=_join_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_host = threading.Thread(target=_run_host, name="ui-err-host")
    t_join = threading.Thread(target=_run_join, name="ui-err-join")
    t_host.start()
    t_join.start()
    t_host.join(timeout=10.0)
    t_join.join(timeout=10.0)

    assert not t_host.is_alive()
    assert not t_join.is_alive()
    assert errors == []

    assert any("Error loading config:" in line for line in host_outputs)
    assert any("[ERROR:NOT_ENOUGH_PLAYERS]" in line for line in host_outputs)
    assert any("already taken" in line for line in join_outputs)
    assert results["host"].started is True
    assert results["join"].started is True
    assert results["host"].game_over is not None
    assert results["host"].game_over["winner_username"] == "Alice"
    assert results["join"].game_over == results["host"].game_over
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


class _RejectOnceEngine(FakeGameEngine):
    """Test engine wrapper rejecting the opening 'h1' move once via InvalidCardError."""

    def __init__(self, config: GameConfig) -> None:
        super().__init__(
            config=config,
            hands={"player-1": ["h1", "h2"], "player-2": ["j1", "j2"]},
        )
        self._rejected_once = False

    def handle_action(self, action: GameAction) -> EngineResult:
        played_ids = list(action.payload.get("card_ids", ()))
        if not self._rejected_once and "h1" in played_ids:
            self._rejected_once = True
            raise InvalidCardError("Rule blocked card 'h1' on opening move.")
        return super().handle_action(action)


def test_app_table_server_error_display_and_out_of_turn_ui_guard(
    tmp_path: Path,
) -> None:
    cfg_path = _write_config(tmp_path, min_players=2, initial_hand_size=2)

    port_ready = threading.Event()
    joiner_in_lobby = threading.Event()
    bound_port: dict[str, int] = {}

    host_outputs: list[str] = []
    join_outputs: list[str] = []
    join_prompts: list[str] = []
    results: dict[str, ConsoleAppResult] = {}
    errors: list[BaseException] = []

    host_responses = iter(
        [
            "1",
            str(cfg_path),
            "Alice",
            "127.0.0.1",
            "0",
            "start",
            "99",  # local invalid selection -> never sends ACTION
            "1",   # 'h1' -> server ERROR: Rule blocked card 'h1' on opening move.
            "2",   # 'h2' -> succeeds
            "1",   # 'h1' -> wins
        ]
    )

    def _host_input(prompt: str = "") -> str:
        if prompt.startswith("Lobby command"):
            assert joiner_in_lobby.wait(timeout=5.0), "Timed out waiting for joiner"
        try:
            return next(host_responses)
        except StopIteration as exc:
            raise AssertionError(f"Unexpected extra host prompt {prompt!r}") from exc

    def _host_output(text: str = "") -> None:
        line = str(text)
        host_outputs.append(line)
        parsed_port = _parse_join_port(line)
        if parsed_port is not None:
            bound_port["port"] = parsed_port
        if "Alice (player-1) [HOST] (you)" in line and "port" in bound_port:
            port_ready.set()

    def _join_input(prompt: str = "") -> str:
        join_prompts.append(prompt)
        idx = len(join_prompts)
        if idx == 1:
            return "2"
        if idx == 2:
            return "127.0.0.1"
        if idx == 3:
            return str(bound_port["port"])
        if idx == 4:
            return "Bob"
        if idx == 5:
            return "1"
        raise AssertionError(f"Unexpected extra joiner prompt {prompt!r}")

    def _join_output(text: str = "") -> None:
        line = str(text)
        join_outputs.append(line)
        if "Bob (player-2)" in line and "Waiting for host to start..." in line:
            joiner_in_lobby.set()

    def _run_host() -> None:
        try:
            results["host"] = run_app(
                engine_factory=lambda cfg: _RejectOnceEngine(cfg),
                shutdown_mode=ShutdownMode.CLOSE,
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_host_input,
                output_fn=_host_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _run_join() -> None:
        try:
            assert port_ready.wait(timeout=5.0), "Timed out waiting for host port"
            results["join"] = run_app(
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_join_input,
                output_fn=_join_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_host = threading.Thread(target=_run_host, name="ui-tblerr-host")
    t_join = threading.Thread(target=_run_join, name="ui-tblerr-join")
    t_host.start()
    t_join.start()
    t_host.join(timeout=10.0)
    t_join.join(timeout=10.0)

    assert not t_host.is_alive()
    assert not t_join.is_alive()
    assert errors == []

    assert any("Invalid card selection" in line for line in host_outputs)
    assert any(
        "[ERROR:INVALID_CARD] Rule blocked card 'h1' on opening move." in line
        for line in host_outputs
    )
    assert not any("[ERROR:" in line for line in join_outputs)
    assert len(join_prompts) == 5
    assert results["host"].game_over is not None
    assert results["host"].game_over["winner_username"] == "Alice"
    assert results["join"].game_over == results["host"].game_over
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_app_unexpected_disconnect_during_table_session_forfeit_game_over(
    tmp_path: Path,
) -> None:
    cfg_path = _write_config(tmp_path, min_players=2, initial_hand_size=2)

    port_ready = threading.Event()
    joiner_in_lobby = threading.Event()
    bound_port: dict[str, int] = {}

    host_outputs: list[str] = []
    join_outputs: list[str] = []
    results: dict[str, ConsoleAppResult] = {}
    errors: list[BaseException] = []

    host_responses = iter(["1", str(cfg_path), "Alice", "127.0.0.1", "0", "start", "1"])

    def _host_input(prompt: str = "") -> str:
        if prompt.startswith("Lobby command"):
            assert joiner_in_lobby.wait(timeout=5.0), "Timed out waiting for joiner"
        try:
            return next(host_responses)
        except StopIteration as exc:
            raise AssertionError(f"Unexpected extra host prompt {prompt!r}") from exc

    def _host_output(text: str = "") -> None:
        line = str(text)
        host_outputs.append(line)
        parsed_port = _parse_join_port(line)
        if parsed_port is not None:
            bound_port["port"] = parsed_port
        if "Alice (player-1) [HOST] (you)" in line and "port" in bound_port:
            port_ready.set()

    join_prompts: list[str] = []

    def _join_input(prompt: str = "") -> str:
        join_prompts.append(prompt)
        idx = len(join_prompts)
        if idx == 1:
            return "2"
        if idx == 2:
            return "127.0.0.1"
        if idx == 3:
            return str(bound_port["port"])
        if idx == 4:
            return "Bob"
        if idx == 5:
            return "q"  # Bob quits mid-game -> server removes Bob -> forfeit GAME_OVER
        raise AssertionError(f"Unexpected extra joiner prompt {prompt!r}")

    def _join_output(text: str = "") -> None:
        line = str(text)
        join_outputs.append(line)
        if "Bob (player-2)" in line and "Waiting for host to start..." in line:
            joiner_in_lobby.set()

    def _run_host() -> None:
        try:
            results["host"] = run_app(
                engine_factory=lambda cfg: FakeGameEngine(config=cfg),
                shutdown_mode=ShutdownMode.CLOSE,
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_host_input,
                output_fn=_host_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _run_join() -> None:
        try:
            assert port_ready.wait(timeout=5.0), "Timed out waiting for host port"
            results["join"] = run_app(
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_join_input,
                output_fn=_join_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_host = threading.Thread(target=_run_host, name="ui-forfeit-host")
    t_join = threading.Thread(target=_run_join, name="ui-forfeit-join")
    t_host.start()
    t_join.start()
    t_host.join(timeout=10.0)
    t_join.join(timeout=10.0)

    assert not t_host.is_alive()
    assert not t_join.is_alive()
    assert errors == []

    assert results["join"].started is True
    assert results["join"].quit_requested is True

    assert results["host"].started is True
    assert results["host"].game_over is not None
    assert results["host"].game_over["phase"] == GamePhase.FINISHED.value
    assert results["host"].game_over["reason"] == "insufficient_players"
    assert results["host"].game_over["winner_username"] == "Alice"

    host_text = "\n".join(host_outputs)
    assert "GAME OVER" in host_text
    assert "YOU WIN! (Alice (player-1))" in host_text
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_app_r5_decoupling_missing_engine_and_clean_quit() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    forbidden_prefixes = ("tests", "tkinter", "pygame", "readline", "select")
    for rel_path in (
        Path("src/cardy/ui/app.py"),
        Path("src/cardy/ui/__init__.py"),
        Path("src/cardy/__main__.py"),
    ):
        source = (repo_root / rel_path).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == p or alias.name.startswith(f"{p}.")
                        for p in forbidden_prefixes
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(
                    node.module == p or node.module.startswith(f"{p}.")
                    for p in forbidden_prefixes
                )
        assert "FakeGameEngine" not in source

    responses = iter(["1", "3"])
    outputs: list[str] = []

    res = run_app(
        engine_factory=None,
        input_fn=lambda _p: next(responses),
        output_fn=outputs.append,
    )

    assert res == ConsoleAppResult(quit_requested=True)
    assert any(
        "GameEngineProtocol" in line and "engine_factory" in line for line in outputs
    )
    assert any("Goodbye" in line for line in outputs)
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_python_module_cardy_cli_smoke_help_and_quit() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    src_dir = str(repo_root / "src")
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{src_dir}{os.pathsep}{repo_root}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else f"{src_dir}{os.pathsep}{repo_root}"
    )

    help_proc = subprocess.run(
        [sys.executable, "-m", "cardy", "--help"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "--engine-factory" in help_proc.stdout

    quit_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "cardy",
            "--engine-factory",
            "tests.doubles.fake_engine:FakeGameEngine",
        ],
        cwd=str(repo_root),
        env=env,
        input="3\n",
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert quit_proc.returncode == 0, quit_proc.stderr
    assert "=== Cardy Start Screen ===" in quit_proc.stdout
    assert "Goodbye!" in quit_proc.stdout


def test_app_active_player_at_prompt_receives_forfeit_game_over_when_opponent_drops_tcp(
    tmp_path: Path,
) -> None:
    """Regression test: active player blocked at input_fn gets forfeit GAME_OVER after CLOSE."""
    cfg_path = _write_config(tmp_path, min_players=2, initial_hand_size=2)

    port_ready = threading.Event()
    joiner_in_lobby = threading.Event()
    host_at_card_prompt = threading.Event()
    server_stopped_after_forfeit = threading.Event()
    bound_port: dict[str, int] = {}

    host_outputs: list[str] = []
    join_outputs: list[str] = []
    results: dict[str, ConsoleAppResult] = {}
    errors: list[BaseException] = []

    host_responses = iter(["1", str(cfg_path), "Alice", "127.0.0.1", "0", "start"])

    def _host_input(prompt: str = "") -> str:
        if prompt.startswith("Lobby command"):
            assert joiner_in_lobby.wait(timeout=5.0), "Timed out waiting for Bob"
        if prompt.startswith("Select a card to play"):
            host_at_card_prompt.set()
            assert server_stopped_after_forfeit.wait(timeout=5.0), (
                "Timed out waiting for forfeit GAME_OVER + server CLOSE"
            )
            return "1"
        try:
            return next(host_responses)
        except StopIteration as exc:
            raise AssertionError(f"Unexpected extra host prompt {prompt!r}") from exc

    def _host_output(text: str = "") -> None:
        line = str(text)
        host_outputs.append(line)
        parsed_port = _parse_join_port(line)
        if parsed_port is not None:
            bound_port["port"] = parsed_port
        if "Alice (player-1) [HOST] (you)" in line and "port" in bound_port:
            port_ready.set()

    def _join_output(text: str = "") -> None:
        line = str(text)
        join_outputs.append(line)
        if "Bob (player-2)" in line and "Waiting for host to start..." in line:
            joiner_in_lobby.set()

    def _run_host() -> None:
        try:
            results["host"] = run_app(
                engine_factory=lambda cfg: FakeGameEngine(config=cfg),
                shutdown_mode=ShutdownMode.CLOSE,
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_host_input,
                output_fn=_host_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _run_join() -> None:
        try:
            assert port_ready.wait(timeout=5.0), "Timed out waiting for host port"
            from cardy.ui.start_screen import join_game

            join_res = join_game(
                "127.0.0.1",
                bound_port["port"],
                "Bob",
                connect_timeout=3.0,
            )
            try:
                from cardy.ui.lobby_screen import run_lobby_screen

                lobby_res = run_lobby_screen(
                    join_res.client,
                    input_fn=lambda _p: (_ for _ in ()).throw(
                        AssertionError("Non-host should not be prompted in lobby")
                    ),
                    output_fn=_join_output,
                    poll_timeout=0.05,
                )
                assert lobby_res.started is True
                assert host_at_card_prompt.wait(timeout=5.0)
                # Abruptly close Bob's underlying TCP socket while Alice is at input_fn
                if join_res.client._sock is not None:
                    join_res.client._sock.close()
            finally:
                join_res.client.close()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_host = threading.Thread(target=_run_host, name="ui-drop-host")
    t_join = threading.Thread(target=_run_join, name="ui-drop-join")
    t_host.start()
    t_join.start()

    t_join.join(timeout=10.0)
    assert not t_join.is_alive()
    # Wait until server accept thread has terminated under ShutdownMode.CLOSE
    assert _wait_until(
        lambda: not any(
            t.name.startswith("cardy-server-") for t in _active_cardy_threads()
        )
    )
    # Give host client's _recv_loop a moment to mark disconnected after receiving GAME_OVER
    assert _wait_until(
        lambda: not any(
            t.name.startswith("cardy-client-") for t in _active_cardy_threads()
        )
    )
    server_stopped_after_forfeit.set()

    t_host.join(timeout=10.0)
    assert not t_host.is_alive()
    assert errors == []

    host_res = results["host"]
    assert host_res.started is True
    assert host_res.disconnected is False
    assert host_res.quit_requested is False
    assert host_res.game_over == {
        "phase": "FINISHED",
        "reason": "insufficient_players",
        "winner_id": "player-1",
        "winner_username": "Alice",
    }
    assert sum("================== GAME OVER ==================" in line for line in host_outputs) == 1
    assert any("YOU WIN! (Alice (player-1))" in line for line in host_outputs)
    assert not any("Disconnected from server." in line for line in host_outputs)
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_app_president_style_pass_flow_shows_labels_and_reset(
    tmp_path: Path,
) -> None:
    cfg_path = _write_config(
        tmp_path, min_players=3, max_players=3, initial_hand_size=2
    )
    card_attributes = {
        "h1": {"rank": "10", "suit": "spades"},
        "h2": {"rank": "Q", "suit": "hearts"},
        "j1": {"rank": "3", "suit": "clubs"},
        "j2": {"rank": "4", "suit": "clubs"},
        "k1": {"rank": "5", "suit": "diamonds"},
        "k2": {"rank": "6", "suit": "diamonds"},
    }

    port_ready = threading.Event()
    bob_in_lobby = threading.Event()
    carol_in_lobby = threading.Event()
    bound_port: dict[str, int] = {}

    outputs: dict[str, list[str]] = {"alice": [], "bob": [], "carol": []}
    prompts: dict[str, list[str]] = {"alice": [], "bob": [], "carol": []}
    results: dict[str, ConsoleAppResult] = {}
    errors: list[BaseException] = []

    host_responses = iter(
        ["1", str(cfg_path), "Alice", "127.0.0.1", "0", "start", "1", "1"]
    )

    def _host_input(prompt: str = "") -> str:
        prompts["alice"].append(prompt)
        if prompt.startswith("Lobby command"):
            assert carol_in_lobby.wait(timeout=5.0), "Timed out waiting for Carol"
        try:
            return next(host_responses)
        except StopIteration as exc:
            raise AssertionError(f"Unexpected extra host prompt {prompt!r}") from exc

    def _host_output(text: str = "") -> None:
        line = str(text)
        outputs["alice"].append(line)
        parsed_port = _parse_join_port(line)
        if parsed_port is not None:
            bound_port["port"] = parsed_port
        if "Alice (player-1) [HOST] (you)" in line and "port" in bound_port:
            port_ready.set()

    def _make_joiner_input(name: str) -> Any:
        def _join_input(prompt: str = "") -> str:
            prompts[name.lower()].append(prompt)
            idx = len(prompts[name.lower()])
            if idx == 1:
                return "2"
            if idx == 2:
                return "127.0.0.1"
            if idx == 3:
                return str(bound_port["port"])
            if idx == 4:
                return name
            if idx == 5:
                assert prompt.startswith("Select a card to play"), prompt
                assert "'pass'" in prompt
                return "pass"
            raise AssertionError(f"Unexpected {name} prompt #{idx} {prompt!r}")

        return _join_input

    def _make_joiner_output(name: str, ready: threading.Event) -> Any:
        def _join_output(text: str = "") -> None:
            line = str(text)
            outputs[name.lower()].append(line)
            if f"{name} (" in line and "Waiting for host to start..." in line:
                ready.set()

        return _join_output

    def _run_host() -> None:
        try:
            results["alice"] = run_app(
                engine_factory=lambda cfg: FakeGameEngine(
                    config=cfg,
                    hands={
                        "player-1": ["h1", "h2"],
                        "player-2": ["j1", "j2"],
                        "player-3": ["k1", "k2"],
                    },
                    card_attributes=card_attributes,
                ),
                shutdown_mode=ShutdownMode.CLOSE,
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_host_input,
                output_fn=_host_output,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _run_joiner(name: str, wait_for: threading.Event, ready: threading.Event) -> None:
        try:
            assert wait_for.wait(timeout=5.0), f"{name} timed out waiting to join"
            results[name.lower()] = run_app(
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=_make_joiner_input(name),
                output_fn=_make_joiner_output(name, ready),
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [
        threading.Thread(target=_run_host, name="ui-e2e-pass-alice"),
        threading.Thread(
            target=_run_joiner,
            args=("Bob", port_ready, bob_in_lobby),
            name="ui-e2e-pass-bob",
        ),
        threading.Thread(
            target=_run_joiner,
            args=("Carol", bob_in_lobby, carol_in_lobby),
            name="ui-e2e-pass-carol",
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15.0)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []

    alice_text = "\n".join(outputs["alice"])
    bob_text = "\n".join(outputs["bob"])
    carol_text = "\n".join(outputs["carol"])

    # Server display labels in the hand and in the Last Action line.
    assert "  1. 10 spades" in alice_text
    assert "  2. Q hearts" in alice_text
    assert "Last Action: Alice played 10 spades" in bob_text
    assert "Top Card: 10 spades" in bob_text

    # Bob passes: Alice and Carol see the line.
    for text in (alice_text, carol_text):
        assert "Last Action: Bob passed" in text

    # Carol passes: the sub-round resets and Alice leads on a clean table.
    assert "Last Action: Carol passed" in alice_text
    reset_idx = alice_text.rindex("Last Action: Carol passed")
    assert "Table Pile: 0 card(s)" in alice_text[reset_idx:]

    assert results["alice"].game_over is not None
    assert results["alice"].game_over["winner_username"] == "Alice"
    assert results["bob"].game_over == results["alice"].game_over
    assert results["carol"].game_over == results["alice"].game_over
    assert len(prompts["bob"]) == 5
    assert len(prompts["carol"]) == 5
    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)

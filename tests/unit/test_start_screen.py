"""Unit tests for the Windows console Start Screen (Issue #30)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import socket
import threading
import time
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.networking.client import CardyClient, ClientError
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.start_screen import (
    StartScreenError,
    StartScreenResult,
    host_game,
    join_game,
    run_start_screen,
)
from tests.doubles.fake_engine import FakeGameEngine


def _make_scripted_io(
    responses: list[str | BaseException],
) -> tuple[Any, list[str]]:
    iterator = iter(responses)
    outputs: list[str] = []

    def _input(prompt: str = "") -> str:
        outputs.append(prompt)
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

    return _input, outputs


def _write_config_file(
    path: Path,
    *,
    deck_size: int = 52,
    initial_hand_size: int = 1,
    min_players: int = 2,
    max_players: int = 4,
    game_name: str = "test-cardy",
) -> Path:
    payload = {
        "deck_size": deck_size,
        "initial_hand_size": initial_hand_size,
        "min_players": min_players,
        "max_players": max_players,
        "game_name": game_name,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _recv_until_type(
    client: CardyClient, msg_type: MessageType, timeout: float = 3.0
) -> WireMessage:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        msg = client.receive(timeout=remaining)
        if msg is None:
            if not client.is_connected:
                break
            continue
        if msg.type is msg_type:
            return msg
    raise AssertionError(f"Timed out waiting for {msg_type.value}.")


def _wait_for_eof(client: CardyClient, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        item = client.receive(timeout=remaining)
        if item is None and not client.is_connected:
            return
    raise AssertionError(
        f"Client {client.player_id!r} did not reach clean EOF within {timeout}s."
    )


def _unused_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_start_screen_module_respects_r5_decoupling_and_windows_constraints() -> None:
    module_path = (
        Path(__file__).resolve().parents[2] / "src" / "cardy" / "ui" / "start_screen.py"
    )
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

    forbidden_prefixes = ("tests", "tkinter", "pygame", "readline", "select")
    for mod in imported_modules:
        assert not any(
            mod == prefix or mod.startswith(f"{prefix}.")
            for prefix in forbidden_prefixes
        ), f"Forbidden module imported in start_screen.py: {mod}"
    assert "FakeGameEngine" not in imported_names
    assert "FakeGameEngine" not in source


@pytest.mark.parametrize("choice", ["3", "q", "QUIT", "exit"])
def test_run_start_screen_quit_options_return_none(choice: str) -> None:
    outputs: list[str] = []
    input_fn, outputs = _make_scripted_io([choice])

    result = run_start_screen(input_fn=input_fn, output_fn=outputs.append)

    assert result is None
    assert any("Goodbye" in line for line in outputs)


def test_run_start_screen_handles_eof_and_keyboard_interrupt_cleanly() -> None:
    for exc in (EOFError(), KeyboardInterrupt()):
        input_fn, outputs = _make_scripted_io([exc])
        result = run_start_screen(input_fn=input_fn, output_fn=outputs.append)
        assert result is None
        assert any("Exiting" in line for line in outputs)

    # EOF mid-flow during join prompts also returns None cleanly
    input_fn, outputs = _make_scripted_io(["2", EOFError()])
    assert run_start_screen(input_fn=input_fn, output_fn=outputs.append) is None


def test_run_start_screen_invalid_menu_choice_reprompts() -> None:
    input_fn, outputs = _make_scripted_io(["", "9", "invalid", "3"])

    result = run_start_screen(input_fn=input_fn, output_fn=outputs.append)

    assert result is None
    invalid_msgs = [line for line in outputs if "Invalid choice" in line]
    assert len(invalid_msgs) == 3


def test_r5_missing_engine_factory_is_rejected_cleanly(tmp_path: Path) -> None:
    cfg_path = _write_config_file(tmp_path / "valid.json")

    with pytest.raises(StartScreenError, match="GameEngineProtocol"):
        host_game(cfg_path, "Alice", engine_factory=None)

    input_fn, outputs = _make_scripted_io(["1", "3"])
    result = run_start_screen(
        engine_factory=None,
        input_fn=input_fn,
        output_fn=outputs.append,
    )

    assert result is None
    assert any(
        "GameEngineProtocol" in line and "engine_factory" in line for line in outputs
    )


def test_host_flow_handles_invalid_configs_quotes_and_back_command(
    tmp_path: Path,
) -> None:
    missing_path = tmp_path / "does_not_exist.json"
    bad_json_path = tmp_path / "bad.json"
    bad_json_path.write_text("{not valid json", encoding="utf-8")
    invalid_schema_path = tmp_path / "invalid_schema.json"
    invalid_schema_path.write_text(
        json.dumps(
            {
                "deck_size": 52,
                "initial_hand_size": 3,
                "min_players": 1,
                "max_players": 4,
            }
        ),
        encoding="utf-8",
    )
    valid_path = _write_config_file(tmp_path / "valid.json", game_name="QuotedCardy")

    # First go through invalid paths, then cancel with 'back'
    input_fn_back, outputs_back = _make_scripted_io(
        [
            "1",
            "",
            str(missing_path),
            str(bad_json_path),
            str(invalid_schema_path),
            "back",
            "3",
        ]
    )
    result_back = run_start_screen(
        engine_factory=lambda cfg: FakeGameEngine(config=cfg),
        input_fn=input_fn_back,
        output_fn=outputs_back.append,
    )
    assert result_back is None
    assert any("cannot be empty" in line for line in outputs_back)
    assert len([line for line in outputs_back if "Error loading config:" in line]) == 3

    # Next test quoted path + invalid username + invalid bind port -> success
    quoted = f'"{valid_path}"'
    input_fn_ok, outputs_ok = _make_scripted_io(
        [
            "host",
            quoted,
            "   ",
            "Alice",
            "",
            "bad-port",
            "70000",
            "-1",
            "",
        ]
    )
    result: StartScreenResult | None = None
    try:
        result = run_start_screen(
            engine_factory=lambda cfg: FakeGameEngine(config=cfg),
            shutdown_mode=ShutdownMode.KEEP_OPEN,
            input_fn=input_fn_ok,
            output_fn=outputs_ok.append,
        )
        assert result is not None
        assert result.mode == "host"
        assert result.username == "Alice"
        assert result.host == "127.0.0.1"
        assert result.port > 0
        assert result.server is not None and result.server.is_running
        assert result.server.port == result.port
        assert result.client.is_connected is True
        assert result.client.is_host is True
        assert result.config == GameConfig.from_json_file(valid_path)
        assert any(str(result.port) in line for line in outputs_ok)
    finally:
        if result is not None:
            result.client.close()
            if result.server is not None:
                result.server.stop()


def test_host_flow_binds_wildcard_and_stops_server_if_client_connect_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = _write_config_file(tmp_path / "wildcard.json")

    # 0.0.0.0 bind host should connect local host client to 127.0.0.1
    res: StartScreenResult | None = None
    try:
        res = host_game(
            cfg_path,
            "HostUser",
            engine_factory=lambda cfg: FakeGameEngine(config=cfg),
            bind_host="0.0.0.0",
            bind_port=0,
            shutdown_mode="KEEP_OPEN",
        )
        assert res.host == "127.0.0.1"
        assert res.port > 0
        assert res.client.is_connected is True
        assert res.client.is_host is True
        assert res.server is not None and res.server.is_running is True
    finally:
        if res is not None:
            res.client.close()
            if res.server is not None:
                res.server.stop()

    # If CardyClient.connect fails after server.start(), server.stop() must be called
    started_servers: list[Any] = []
    original_connect = CardyClient.connect

    def _failing_connect(
        self: CardyClient,
        host: str,
        port: int,
        username: str,
        host_token: str | None = None,
        timeout: float = 5.0,
    ) -> WireMessage:
        raise ClientError("Simulated handshake failure", code="SIMULATED_FAIL")

    from cardy.networking.server import CardyServer

    original_start = CardyServer.start

    def _tracking_start(self: CardyServer) -> None:
        original_start(self)
        started_servers.append(self)

    monkeypatch.setattr(CardyClient, "connect", _failing_connect)
    monkeypatch.setattr(CardyServer, "start", _tracking_start)

    with pytest.raises(ClientError, match="Simulated handshake failure"):
        host_game(
            cfg_path,
            "HostUser",
            engine_factory=lambda cfg: FakeGameEngine(config=cfg),
        )

    assert len(started_servers) == 1
    assert started_servers[0].is_running is False
    monkeypatch.setattr(CardyClient, "connect", original_connect)


def test_join_flow_validation_and_connection_error_retry_and_back() -> None:
    dead_port = _unused_local_port()
    input_fn, outputs = _make_scripted_io(
        [
            "2",
            "   ",  # empty host
            "127.0.0.1",
            "0",  # invalid join port (must be 1..65535)
            "65536",
            "abc",
            str(dead_port),
            "   ",  # empty username
            "Bob",
            "cancel",  # cancel after connection failure
            "quit",
        ]
    )

    result = run_start_screen(
        connect_timeout=0.5,
        input_fn=input_fn,
        output_fn=outputs.append,
    )

    assert result is None
    assert any("Server IP/host cannot be empty" in line for line in outputs)
    assert len([line for line in outputs if "Port must be" in line]) == 3
    assert any("Username cannot be empty" in line for line in outputs)
    assert any(f"Error joining 127.0.0.1:{dead_port}" in line for line in outputs)


def test_real_tcp_host_and_join_start_screen_and_game_lifecycle(tmp_path: Path) -> None:
    cfg_path = _write_config_file(
        tmp_path / "match.json",
        deck_size=52,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        game_name="StartScreenMatch",
    )

    host_in, host_out = _make_scripted_io(
        [
            "1",
            str(cfg_path),
            "Alice",
            "127.0.0.1",
            "0",
        ]
    )

    host_result: StartScreenResult | None = None
    join_result: StartScreenResult | None = None
    try:
        host_result = run_start_screen(
            engine_factory=lambda cfg: FakeGameEngine(
                config=cfg,
                hands={"player-1": ["ace-spades"], "player-2": ["king-hearts"]},
            ),
            shutdown_mode=ShutdownMode.CLOSE,
            socket_timeout=0.05,
            input_fn=host_in,
            output_fn=host_out.append,
        )
        assert host_result is not None
        assert host_result.mode == "host"
        assert host_result.server is not None
        assert host_result.router is not None
        assert host_result.lobby is not None
        assert host_result.client.is_host is True

        # Joiner first tries duplicate username 'Alice' (rejected cleanly), then joins as 'Bob'
        join_in, join_out = _make_scripted_io(
            [
                "2",
                host_result.host,
                str(host_result.port),
                "Alice",
                host_result.host,
                str(host_result.port),
                "Bob",
            ]
        )
        join_result = run_start_screen(
            input_fn=join_in,
            output_fn=join_out.append,
        )
        assert join_result is not None
        assert join_result.mode == "join"
        assert join_result.server is None
        assert join_result.router is None
        assert join_result.lobby is None
        assert join_result.username == "Bob"
        assert join_result.client.is_connected is True
        assert join_result.client.is_host is False
        assert any("already taken" in line for line in join_out)

        assert host_result.lobby.player_count == 2
        _recv_until_type(host_result.client, MessageType.LOBBY_UPDATE)
        _recv_until_type(join_result.client, MessageType.LOBBY_UPDATE)

        # Verify router wired by start_screen drives full game to GAME_OVER + CLOSE
        host_result.client.send_start_game()
        s_host = _recv_until_type(host_result.client, MessageType.STATE_UPDATE)
        s_join = _recv_until_type(join_result.client, MessageType.STATE_UPDATE)
        assert s_host.payload["phase"] == "PLAYING"
        assert s_join.payload["phase"] == "PLAYING"
        assert host_result.lobby.phase is GamePhase.PLAYING

        host_result.client.send_action("play", {"card_ids": ["ace-spades"]})
        go_host = _recv_until_type(host_result.client, MessageType.GAME_OVER)
        go_join = _recv_until_type(join_result.client, MessageType.GAME_OVER)
        assert go_host.payload["winner_username"] == "Alice"
        assert go_join.payload == go_host.payload

        _wait_for_eof(host_result.client)
        _wait_for_eof(join_result.client)
        assert host_result.router.game_over_coordinator is not None
        assert host_result.router.game_over_coordinator.wait_for_shutdown(timeout=3.0)
        assert host_result.server.is_running is False
    finally:
        if join_result is not None:
            join_result.client.close()
        if host_result is not None:
            host_result.client.close()
            if host_result.server is not None and host_result.server.is_running:
                host_result.server.stop()


def test_join_game_direct_validation_and_default_join_host(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        join_game("", 9000, "Bob")
    with pytest.raises(ValueError):
        join_game("127.0.0.1", 0, "Bob")
    with pytest.raises(ValueError):
        join_game("127.0.0.1", 9000, "   ")

    cfg_path = _write_config_file(tmp_path / "default_host.json")
    host_res: StartScreenResult | None = None
    join_res: StartScreenResult | None = None
    try:
        host_res = host_game(
            cfg_path,
            "HostA",
            engine_factory=lambda cfg: FakeGameEngine(config=cfg),
            shutdown_mode=ShutdownMode.KEEP_OPEN,
            socket_timeout=0.05,
        )
        join_in, join_out = _make_scripted_io(
            ["2", "", str(host_res.port), "GuestB"]
        )
        join_res = run_start_screen(
            default_join_host="127.0.0.1",
            input_fn=join_in,
            output_fn=join_out.append,
        )
        assert join_res is not None
        assert join_res.host == "127.0.0.1"
        assert join_res.port == host_res.port
        assert join_res.username == "GuestB"
        assert join_res.client.is_connected is True
    finally:
        if join_res is not None:
            join_res.client.close()
        if host_res is not None:
            host_res.client.close()
            if host_res.server is not None:
                host_res.server.stop()


def test_host_flow_stops_server_if_on_server_started_raises(tmp_path: Path) -> None:
    from cardy.ui.start_screen import _start_host_session

    cfg_path = _write_config_file(tmp_path / "interrupt_host.json")
    config = GameConfig.from_json_file(cfg_path)

    def _active_cardy_threads() -> list[threading.Thread]:
        return [
            t
            for t in threading.enumerate()
            if t.is_alive() and t.name.startswith("cardy-")
        ]

    # 1. Direct _start_host_session check with KeyboardInterrupt and RuntimeError
    for exc in (KeyboardInterrupt(), RuntimeError("boom")):
        def _failing_callback(*_args: Any, _exc: BaseException = exc) -> None:
            raise _exc

        with pytest.raises(type(exc)):
            _start_host_session(
                config=config,
                username="Alice",
                engine_factory=lambda cfg: FakeGameEngine(config=cfg),
                socket_timeout=0.05,
                on_server_started=_failing_callback,
            )
        assert _active_cardy_threads() == []

    # 2. run_start_screen check when output_fn raises KeyboardInterrupt on "Server listening on"
    outputs: list[str] = []
    input_fn, _ = _make_scripted_io(["1", str(cfg_path), "Alice", "127.0.0.1", "0"])

    def _interrupt_on_listen(text: str = "") -> None:
        line = str(text)
        outputs.append(line)
        if "Server listening on" in line:
            raise KeyboardInterrupt()

    res = run_start_screen(
        engine_factory=lambda cfg: FakeGameEngine(config=cfg),
        socket_timeout=0.05,
        input_fn=input_fn,
        output_fn=_interrupt_on_listen,
    )
    assert res is None
    assert any("Server listening on" in line for line in outputs)
    assert any("Exiting Cardy." in line for line in outputs)
    assert _active_cardy_threads() == []


def test_start_host_session_connects_host_before_on_server_started_preventing_lockout(
    tmp_path: Path,
) -> None:
    """Regression test: host always claims player-1 before on_server_started runs."""
    from cardy.ui.start_screen import _start_host_session

    cfg_path = _write_config_file(
        tmp_path / "max2.json",
        min_players=2,
        max_players=2,
        game_name="Max2LockoutTest",
    )
    config = GameConfig.from_json_file(cfg_path)

    for attempt in range(3):
        joined_results: list[StartScreenResult] = []
        join_errors: list[ClientError] = []
        unexpected_errors: list[BaseException] = []
        result_lock = threading.Lock()
        barrier = threading.Barrier(2)

        def _spawn_eager_joiners(
            _b_host: str, _b_port: int, c_host: str, c_port: int
        ) -> None:
            def _eager_join(idx: int) -> None:
                try:
                    barrier.wait(timeout=3.0)
                    res = join_game(
                        c_host,
                        c_port,
                        f"Eager{idx}",
                        connect_timeout=3.0,
                    )
                    with result_lock:
                        joined_results.append(res)
                except ClientError as exc:
                    with result_lock:
                        join_errors.append(exc)
                except BaseException as exc:  # pragma: no cover - diagnostic capture
                    with result_lock:
                        unexpected_errors.append(exc)

            threads = [
                threading.Thread(target=_eager_join, args=(i,))
                for i in range(2)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

        host_res: StartScreenResult | None = None
        try:
            host_res = _start_host_session(
                config=config,
                username=f"Host{attempt}",
                engine_factory=lambda cfg: FakeGameEngine(config=cfg),
                shutdown_mode=ShutdownMode.KEEP_OPEN,
                socket_timeout=0.05,
                on_server_started=_spawn_eager_joiners,
            )
            assert unexpected_errors == []
            assert host_res.client.is_connected is True
            assert host_res.client.is_host is True
            assert host_res.client.player_id == "player-1"
            assert host_res.lobby is not None
            assert host_res.lobby.player_count == 2

            assert len(joined_results) == 1
            assert joined_results[0].client.player_id == "player-2"
            assert joined_results[0].client.is_host is False
            assert len(join_errors) == 1
            assert join_errors[0].code == "LOBBY_FULL"
        finally:
            for jr in joined_results:
                jr.client.close()
            if host_res is not None:
                host_res.client.close()
                if host_res.server is not None and host_res.server.is_running:
                    host_res.server.stop()


def test_host_and_join_forward_callbacks_before_first_lobby_update(
    tmp_path: Path,
) -> None:
    config_path = _write_config_file(tmp_path / "config.json")
    seen: dict[str, list[WireMessage]] = {"host": [], "join": []}
    got_lobby = {"host": threading.Event(), "join": threading.Event()}
    dropped = threading.Event()
    disconnects: dict[str, list[Exception | None]] = {"host": [], "join": []}

    def _on_message(who: str) -> Any:
        def _callback(msg: WireMessage) -> None:
            seen[who].append(msg)
            if msg.type is MessageType.LOBBY_UPDATE:
                got_lobby[who].set()

        return _callback

    def _on_disconnect(who: str) -> Any:
        def _callback(reason: Exception | None) -> None:
            disconnects[who].append(reason)
            if all(disconnects.values()):
                dropped.set()

        return _callback

    host = host_game(
        config_path,
        "alice",
        engine_factory=lambda cfg: FakeGameEngine(),
        on_message=_on_message("host"),
        on_disconnect=_on_disconnect("host"),
    )
    guest: StartScreenResult | None = None
    try:
        guest = join_game(
            host.host,
            host.port,
            "bob",
            on_message=_on_message("join"),
            on_disconnect=_on_disconnect("join"),
        )
        assert got_lobby["host"].wait(3.0)
        assert got_lobby["join"].wait(3.0)
        # The client queue still receives what the callback saw.
        queued = _recv_until_type(guest.client, MessageType.LOBBY_UPDATE)
        assert queued in seen["join"]

        assert host.server is not None
        host.server.stop()
        assert dropped.wait(3.0)
        _wait_for_eof(host.client)
        _wait_for_eof(guest.client)
        assert len(disconnects["host"]) == 1
        assert len(disconnects["join"]) == 1
    finally:
        if guest is not None:
            guest.client.close()
        host.client.close()
        if host.server is not None:
            host.server.stop()

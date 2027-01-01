"""Unit and real-TCP tests for the Windows console Lobby Screen (Issue #31)."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path
import queue
import threading
import time
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.networking.client import CardyClient, ConnectionClosedError
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer, ServerConfig
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.lobby_screen import (
    LobbyScreenResult,
    format_lobby_screen,
    render_lobby_screen,
    run_lobby_screen,
)
from tests.doubles.fake_engine import FakeGameEngine, wire_card


def _sample_lobby_payload(
    *,
    phase: str = "LOBBY",
    host_id: str | None = "player-1",
    players: list[dict[str, Any]] | None = None,
    min_players: int = 2,
    max_players: int = 4,
) -> dict[str, Any]:
    resolved_players = (
        [
            {"player_id": "player-1", "username": "Alice", "is_host": True},
            {"player_id": "player-2", "username": "Bob", "is_host": False},
        ]
        if players is None
        else players
    )
    return {
        "phase": phase,
        "host_id": host_id,
        "players": resolved_players,
        "min_players": min_players,
        "max_players": max_players,
    }


class _StubLobbyClient:
    """In-memory client stub matching the CardyClient interface used by lobby_screen."""

    def __init__(
        self,
        *,
        player_id: str | None = "player-1",
        is_host: bool = True,
        is_connected: bool = True,
        send_error: Exception | None = None,
    ) -> None:
        self.player_id = player_id
        self.is_host = is_host
        self.is_connected = is_connected
        self.send_error = send_error
        self.start_game_calls = 0
        self.sent_hooks: list[Any] = []
        self._queue: queue.Queue[WireMessage | None | BaseException] = queue.Queue()

    def push_message(
        self, msg_type: MessageType, payload: Mapping[str, Any]
    ) -> None:
        self._queue.put(WireMessage(type=msg_type, payload=dict(payload)))

    def push_disconnect(self) -> None:
        self.is_connected = False
        self._queue.put(None)

    def push_exception(self, exc: BaseException) -> None:
        self._queue.put(exc)

    def send_start_game(self) -> None:
        if self.send_error is not None:
            raise self.send_error
        self.start_game_calls += 1
        for hook in self.sent_hooks:
            hook(self)

    def receive(self, timeout: float | None = None) -> WireMessage | None:
        if not self.is_connected and self._queue.empty():
            return None
        try:
            if timeout == 0:
                item = self._queue.get_nowait()
            else:
                item = self._queue.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(item, BaseException):
            raise item
        return item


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


def test_lobby_screen_module_respects_r5_decoupling_and_windows_constraints() -> None:
    module_path = (
        Path(__file__).resolve().parents[2] / "src" / "cardy" / "ui" / "lobby_screen.py"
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
        ), f"Forbidden module imported in lobby_screen.py: {mod}"
    assert "FakeGameEngine" not in imported_names
    assert "FakeGameEngine" not in source


def test_format_lobby_screen_host_vs_non_host_badges_and_counts() -> None:
    payload = _sample_lobby_payload(min_players=2, max_players=4)

    host_view = format_lobby_screen(
        payload,
        local_player_id="player-1",
        is_host=True,
    )
    assert "Phase: LOBBY" in host_view
    assert "Players: 2/4 (min 2, max 4)" in host_view
    assert "Alice (player-1) [HOST] (you)" in host_view
    assert "Bob (player-2)" in host_view
    assert "[HOST] (you)" in host_view
    assert "Start Game" in host_view

    guest_view = format_lobby_screen(
        payload,
        local_player_id="player-2",
        is_host=False,
    )
    assert "Alice (player-1) [HOST]" in guest_view
    assert "Alice (player-1) [HOST] (you)" not in guest_view
    assert "Bob (player-2) (you)" in guest_view
    assert "Waiting for host to start" in guest_view
    assert "start game" not in guest_view.lower()


def test_format_lobby_screen_handles_empty_and_missing_fields() -> None:
    minimal = format_lobby_screen({})
    assert "Phase: LOBBY" in minimal
    assert "Players: 0" in minimal
    assert "(no players connected)" in minimal
    assert "Waiting for host to start" in minimal
    assert "start game" not in minimal.lower()

    host_id_only = format_lobby_screen(
        {
            "host_id": "p9",
            "players": [{"player_id": "p9", "username": "Hosty"}],
            "min_players": 2,
        },
        local_player_id="p9",
        is_host=True,
    )
    assert "Players: 1 (min 2)" in host_id_only
    assert "Hosty (p9) [HOST] (you)" in host_id_only
    assert "Start Game" in host_id_only


def test_render_lobby_screen_invokes_output_fn_and_returns_text() -> None:
    payload = _sample_lobby_payload()
    captured: list[str] = []

    returned = render_lobby_screen(
        payload,
        local_player_id="player-1",
        is_host=True,
        output_fn=captured.append,
    )

    assert len(captured) == 1
    assert captured[0] == returned
    assert "Start Game" in returned


def test_run_lobby_screen_validates_arguments() -> None:
    stub = _StubLobbyClient()
    with pytest.raises(ValueError, match="client"):
        run_lobby_screen(None)  # type: ignore[arg-type]
    for bad_timeout in (
        0,
        0.0,
        -1,
        -0.5,
        True,
        False,
        "0.5",
        None,
        float("nan"),
        float("inf"),
        float("-inf"),
    ):
        with pytest.raises(ValueError, match="poll_timeout"):
            run_lobby_screen(stub, poll_timeout=bad_timeout)  # type: ignore[arg-type]


@pytest.mark.parametrize("start_cmd", ["start", "START GAME", "s", "1"])
def test_run_lobby_screen_host_start_commands_dispatch_start_game(
    start_cmd: str,
) -> None:
    client = _StubLobbyClient(player_id="player-1", is_host=True)
    initial_lobby = _sample_lobby_payload()

    def _respond_with_state(stub: _StubLobbyClient) -> None:
        stub.push_message(
            MessageType.STATE_UPDATE,
            {
                "phase": "PLAYING",
                "you": {"player_id": "player-1", "username": "Alice", "hand": []},
                "players": [],
                "active_player_id": "player-1",
                "table": {"cards": [], "top_card": None, "count": 0},
            },
        )

    client.sent_hooks.append(_respond_with_state)
    input_fn, outputs = _make_scripted_io([start_cmd])

    result = run_lobby_screen(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_lobby=initial_lobby,
        poll_timeout=0.05,
    )

    assert isinstance(result, LobbyScreenResult)
    assert client.start_game_calls == 1
    assert result.started is True
    assert result.initial_state is not None
    assert result.initial_state["phase"] == "PLAYING"
    assert result.latest_lobby == initial_lobby
    assert result.game_over is None
    assert result.disconnected is False
    assert result.quit_requested is False
    assert any("Start Game" in out for out in outputs)


def test_run_lobby_screen_host_refresh_invalid_error_retry_and_quit() -> None:
    client = _StubLobbyClient(player_id="player-1", is_host=True)
    lobby_one = _sample_lobby_payload(
        players=[{"player_id": "player-1", "username": "Alice", "is_host": True}]
    )
    lobby_two = _sample_lobby_payload()

    def _on_first_start(stub: _StubLobbyClient) -> None:
        stub.push_message(
            MessageType.ERROR,
            {
                "code": "NOT_ENOUGH_PLAYERS",
                "message": "At least 2 players are required to start (currently 1).",
            },
        )
        stub.push_message(MessageType.LOBBY_UPDATE, lobby_two)

    client.sent_hooks.append(_on_first_start)
    input_fn, outputs = _make_scripted_io(["unknown", "refresh", "start", "r", "quit"])

    result = run_lobby_screen(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_lobby=lobby_one,
        poll_timeout=0.05,
    )

    assert client.start_game_calls == 1
    assert result.started is False
    assert result.quit_requested is True
    assert result.disconnected is False
    assert result.latest_lobby == lobby_two
    assert any("Invalid command 'unknown'" in out for out in outputs)
    assert any("[ERROR:NOT_ENOUGH_PLAYERS]" in out for out in outputs)
    assert any("Bob (player-2)" in out for out in outputs)
    assert any("Leaving lobby." in out for out in outputs)


@pytest.mark.parametrize("exc", [EOFError(), KeyboardInterrupt()])
def test_run_lobby_screen_host_eof_and_keyboard_interrupt(exc: BaseException) -> None:
    client = _StubLobbyClient(player_id="player-1", is_host=True)
    input_fn, outputs = _make_scripted_io([exc])

    result = run_lobby_screen(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_lobby=_sample_lobby_payload(),
        poll_timeout=0.05,
    )

    assert result.started is False
    assert result.quit_requested is True
    assert result.disconnected is False
    assert any("Leaving lobby." in out for out in outputs)


def test_run_lobby_screen_host_send_error_marks_disconnected() -> None:
    client = _StubLobbyClient(
        player_id="player-1",
        is_host=True,
        send_error=ConnectionClosedError("socket closed"),
    )
    input_fn, outputs = _make_scripted_io(["start"])

    result = run_lobby_screen(
        client,  # type: ignore[arg-type]
        input_fn=input_fn,
        output_fn=outputs.append,
        initial_lobby=_sample_lobby_payload(),
        poll_timeout=0.05,
    )

    assert result.started is False
    assert result.disconnected is True
    assert result.quit_requested is False
    assert any("Connection closed while starting game" in out for out in outputs)


def test_run_lobby_screen_non_host_never_prompts_and_waits_for_state_update() -> None:
    client = _StubLobbyClient(player_id="player-2", is_host=False)
    lobby_initial = _sample_lobby_payload()
    lobby_updated = _sample_lobby_payload(
        players=[
            {"player_id": "player-1", "username": "Alice", "is_host": True},
            {"player_id": "player-2", "username": "Bob", "is_host": False},
            {"player_id": "player-3", "username": "Carol", "is_host": False},
        ]
    )
    state_payload = {
        "phase": "PLAYING",
        "you": {"player_id": "player-2", "username": "Bob", "hand": [{"card_id": "c1"}]},
        "players": [],
        "active_player_id": "player-1",
        "table": {"cards": [], "top_card": None, "count": 0},
    }

    def _forbidden_input(_prompt: str = "") -> str:
        raise AssertionError("input_fn must never be called for non-host players.")

    def _delayed_updates() -> None:
        time.sleep(0.03)
        client.push_message(MessageType.LOBBY_UPDATE, lobby_updated)
        client.push_message(
            MessageType.ERROR,
            {"code": "NOT_HOST", "message": "Only host can start."},
        )
        time.sleep(0.03)
        client.push_message(MessageType.STATE_UPDATE, state_payload)

    outputs: list[str] = []
    client.push_message(MessageType.LOBBY_UPDATE, lobby_initial)
    sender = threading.Thread(target=_delayed_updates, daemon=True)
    sender.start()

    result = run_lobby_screen(
        client,  # type: ignore[arg-type]
        input_fn=_forbidden_input,
        output_fn=outputs.append,
        poll_timeout=0.02,
    )
    sender.join(timeout=2.0)

    assert client.start_game_calls == 0
    assert result.started is True
    assert result.initial_state == state_payload
    assert result.latest_lobby == lobby_updated
    assert result.disconnected is False
    assert result.quit_requested is False
    assert any("Bob (player-2) (you)" in out for out in outputs)
    assert any("Carol (player-3)" in out for out in outputs)
    assert any("[ERROR:NOT_HOST]" in out for out in outputs)
    assert all("start game" not in out.lower() for out in outputs)


def test_run_lobby_screen_handles_game_over_and_disconnect_and_non_host_interrupt() -> None:
    # GAME_OVER in lobby
    go_client = _StubLobbyClient(player_id="player-2", is_host=False)
    go_payload = {
        "phase": "FINISHED",
        "reason": "host_aborted",
        "winner_id": None,
        "winner_username": None,
    }
    go_client.push_message(MessageType.GAME_OVER, go_payload)
    go_outputs: list[str] = []
    go_res = run_lobby_screen(
        go_client,  # type: ignore[arg-type]
        input_fn=lambda _: (_ for _ in ()).throw(AssertionError("unexpected input")),
        output_fn=go_outputs.append,
        initial_lobby=_sample_lobby_payload(),
        poll_timeout=0.02,
    )
    assert go_res.started is False
    assert go_res.game_over == go_payload
    assert go_res.disconnected is False
    assert any("GAME OVER" in out for out in go_outputs)

    # Disconnect while waiting as non-host
    dc_client = _StubLobbyClient(player_id="player-2", is_host=False)
    dc_client.push_disconnect()
    dc_outputs: list[str] = []
    dc_res = run_lobby_screen(
        dc_client,  # type: ignore[arg-type]
        output_fn=dc_outputs.append,
        initial_lobby=_sample_lobby_payload(),
        poll_timeout=0.02,
    )
    assert dc_res.started is False
    assert dc_res.disconnected is True
    assert any("Disconnected from server" in out for out in dc_outputs)

    # KeyboardInterrupt while waiting as non-host
    int_client = _StubLobbyClient(player_id="player-2", is_host=False)
    int_client.push_exception(KeyboardInterrupt())
    int_outputs: list[str] = []
    int_res = run_lobby_screen(
        int_client,  # type: ignore[arg-type]
        output_fn=int_outputs.append,
        initial_lobby=_sample_lobby_payload(),
        poll_timeout=0.02,
    )
    assert int_res.started is False
    assert int_res.quit_requested is True
    assert any("Leaving lobby." in out for out in int_outputs)


def test_real_tcp_multi_client_lobby_error_retry_and_game_transition() -> None:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        game_name="LobbyScreenE2E",
    )
    host_token = "secret-host-token"
    engine = FakeGameEngine(
        config=config,
        hands={"player-1": ["ace-spades"], "player-2": ["king-hearts"]},
    )
    lobby = LobbyManager(config, host_token=host_token)
    server = CardyServer(
        ServerConfig(
            host="127.0.0.1",
            port=0,
            socket_timeout=0.05,
            host_token=host_token,
        )
    )
    router = GameSessionRouter(
        server=server,
        engine=engine,
        lobby=lobby,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
    )

    host_client = CardyClient()
    guest_client = CardyClient()
    server.start()
    try:
        host_client.connect(
            "127.0.0.1",
            server.port,
            "Alice",
            host_token=host_token,
            timeout=3.0,
        )
        assert host_client.is_host is True

        guest_outputs: list[str] = []
        guest_holder: dict[str, LobbyScreenResult] = {}
        guest_errors: list[BaseException] = []
        guest_ready_for_start = threading.Event()
        first_start_rejected = threading.Event()

        def _run_guest_lobby() -> None:
            try:
                guest_client.connect("127.0.0.1", server.port, "Bob", timeout=3.0)
                assert guest_client.is_host is False

                def _guest_output(text: str = "") -> None:
                    guest_outputs.append(str(text))
                    if "Bob (player-2) (you)" in str(text):
                        guest_ready_for_start.set()

                guest_holder["result"] = run_lobby_screen(
                    guest_client,
                    input_fn=lambda _: (_ for _ in ()).throw(
                        AssertionError("Non-host should never be prompted")
                    ),
                    output_fn=_guest_output,
                    poll_timeout=0.05,
                )
            except BaseException as exc:
                guest_errors.append(exc)

        guest_thread = threading.Thread(target=_run_guest_lobby, daemon=True)

        host_outputs: list[str] = []
        host_prompts = iter(["start", "refresh", "start"])

        def _host_input(prompt: str = "") -> str:
            host_outputs.append(prompt)
            cmd = next(host_prompts)
            if cmd == "refresh":
                assert first_start_rejected.wait(timeout=3.0)
                guest_thread.start()
                assert guest_ready_for_start.wait(timeout=3.0)
            return cmd

        def _host_output(text: str = "") -> None:
            msg = str(text)
            host_outputs.append(msg)
            if "[ERROR:NOT_ENOUGH_PLAYERS]" in msg:
                first_start_rejected.set()

        host_result = run_lobby_screen(
            host_client,
            input_fn=_host_input,
            output_fn=_host_output,
            poll_timeout=0.1,
        )

        guest_thread.join(timeout=3.0)
        assert not guest_thread.is_alive()
        assert not guest_errors
        assert "result" in guest_holder
        guest_result = guest_holder["result"]

        # Both clients transitioned cleanly into PLAYING with individualized initial_state
        assert lobby.phase is GamePhase.PLAYING
        assert host_result.started is True
        assert host_result.disconnected is False
        assert host_result.quit_requested is False
        assert host_result.initial_state is not None
        assert host_result.initial_state["phase"] == "PLAYING"
        assert host_result.initial_state["you"]["player_id"] == host_client.player_id
        assert host_result.initial_state["you"]["hand"] == [wire_card("ace-spades")]
        assert host_result.latest_lobby is not None
        assert len(host_result.latest_lobby["players"]) == 2

        assert guest_result.started is True
        assert guest_result.disconnected is False
        assert guest_result.quit_requested is False
        assert guest_result.initial_state is not None
        assert guest_result.initial_state["phase"] == "PLAYING"
        assert guest_result.initial_state["you"]["player_id"] == guest_client.player_id
        assert guest_result.initial_state["you"]["hand"] == [wire_card("king-hearts")]

        # Host saw NOT_ENOUGH_PLAYERS error, then refreshed lobby with Bob, and Start Game option
        assert any("[ERROR:NOT_ENOUGH_PLAYERS]" in line for line in host_outputs)
        assert any("Alice (player-1) [HOST] (you)" in line for line in host_outputs)
        assert any("Bob (player-2)" in line for line in host_outputs)
        assert any("Start Game" in line for line in host_outputs)

        # Guest saw lobby players and never saw Start Game
        assert any("Alice (player-1) [HOST]" in line for line in guest_outputs)
        assert any("Bob (player-2) (you)" in line for line in guest_outputs)
        assert all("start game" not in line.lower() for line in guest_outputs)
    finally:
        guest_client.close()
        host_client.close()
        if server.is_running:
            server.stop()
        assert router.lobby.phase in (GamePhase.LOBBY, GamePhase.PLAYING, GamePhase.FINISHED)

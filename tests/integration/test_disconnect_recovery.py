"""Integration tests for Epic #25: Disconnect Handling & Clean Game Shutdown.

Exercises real localhost TCP multi-client flows combining:
- ``CardyServer`` (#17, #26)
- ``LobbyManager`` (#19)
- ``GameSessionRouter`` (#20)
- ``StateBroadcaster`` (#23) & ``ErrorResponder`` (#24)
- ``DisconnectCoordinator`` (#27)
- ``GameOverCoordinator`` & ``ShutdownMode`` (#28)
- ``FakeGameEngine`` + ``CardyClient`` instances (#18)
"""

from __future__ import annotations

import json
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import cardy.networking as networking
from cardy.contracts.config import GameConfig
from cardy.contracts.engine import (
    EngineResult,
    GameAction,
    GamePhase,
    GameStateProtocol,
)
from cardy.networking import (
    CardyClient,
    CardyServer,
    DisconnectCoordinator,
    ErrorResponder,
    GameOverCoordinator,
    GameSessionRouter,
    LobbyManager,
    ServerConfig,
    ShutdownMode,
    StateBroadcaster,
)
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message
from tests.doubles.fake_engine import FakeGameEngine, wire_card


def _wait_until(
    predicate: Callable[[], bool], timeout: float = 3.0, interval: float = 0.01
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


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
    raise AssertionError(
        f"Timed out waiting for {msg_type.value} on client {client.player_id!r}."
    )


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


def _enable_rst_linger(sock: socket.socket) -> None:
    """Configure SO_LINGER(1, 0) so closing *sock* emits an immediate TCP RST."""
    fmt = "HH" if sys.platform == "win32" else "ii"
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(fmt, 1, 0))


def _active_cardy_threads() -> list[threading.Thread]:
    return [
        t
        for t in threading.enumerate()
        if t.is_alive()
        and (
            t.name.startswith("cardy-server-")
            or t.name.startswith("cardy-client-")
            or t.name.startswith("cardy-gameover-")
        )
    ]


class _SpyEngine:
    """Thin pass-through wrapper recording ``remove_player`` and ``handle_action`` calls."""

    def __init__(self, inner: FakeGameEngine) -> None:
        self._inner = inner
        self.removed_players: list[str] = []
        self.handled_actions: list[GameAction] = []
        self._active_calls = 0
        self.max_concurrent_calls = 0
        self._guard = threading.Lock()

    def _enter(self) -> None:
        with self._guard:
            self._active_calls += 1
            if self._active_calls > self.max_concurrent_calls:
                self.max_concurrent_calls = self._active_calls

    def _exit(self) -> None:
        with self._guard:
            self._active_calls -= 1

    def start_game(self, players: Any) -> GameStateProtocol:
        self._enter()
        try:
            return self._inner.start_game(players)
        finally:
            self._exit()

    def handle_action(self, action: GameAction) -> EngineResult:
        self._enter()
        try:
            self.handled_actions.append(action)
            return self._inner.handle_action(action)
        finally:
            self._exit()

    def remove_player(self, player_id: str) -> EngineResult:
        self._enter()
        try:
            self.removed_players.append(player_id)
            return self._inner.remove_player(player_id)
        finally:
            self._exit()

    def get_state(self) -> GameStateProtocol:
        return self._inner.get_state()


def _create_epic25_stack(
    *,
    hands: dict[str, list[str]] | None = None,
    min_players: int = 2,
    max_players: int = 4,
    initial_hand_size: int = 2,
    host_token: str | None = None,
    shutdown_mode: ShutdownMode = ShutdownMode.CLOSE,
    engine_factory: Callable[[], FakeGameEngine] | None = None,
    on_reset: Callable[[Any], None] | None = None,
    drain_delay: float = 0.05,
    spy_engine: bool = False,
) -> tuple[
    CardyServer,
    LobbyManager,
    FakeGameEngine | _SpyEngine,
    GameSessionRouter,
    StateBroadcaster,
    ErrorResponder,
    DisconnectCoordinator,
    GameOverCoordinator,
]:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=initial_hand_size,
        min_players=min_players,
        max_players=max_players,
        game_name="epic25-integration",
    )
    server = CardyServer(
        ServerConfig(
            host="127.0.0.1",
            port=0,
            socket_timeout=0.05,
            host_token=host_token,
        )
    )
    lobby = LobbyManager(config, host_token=host_token)
    raw_engine = FakeGameEngine(
        config=config,
        hands=hands,
        cards_per_player=initial_hand_size,
    )
    engine: FakeGameEngine | _SpyEngine = _SpyEngine(raw_engine) if spy_engine else raw_engine
    broadcaster = StateBroadcaster(server, lobby)
    error_responder = ErrorResponder(server)
    game_over_coord = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=shutdown_mode,
        engine_factory=engine_factory,
        on_reset=on_reset,
        drain_delay=drain_delay,
    )
    disconnect_coord = DisconnectCoordinator(
        server,
        lobby,
        engine,
        broadcaster,
        game_over_handler=game_over_coord.handle_game_over,
    )
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        broadcaster=broadcaster,
        error_responder=error_responder,
        disconnect_coordinator=disconnect_coord,
        game_over_coordinator=game_over_coord,
        shutdown_mode=shutdown_mode,
    )
    return (
        server,
        lobby,
        engine,
        router,
        broadcaster,
        error_responder,
        disconnect_coord,
        game_over_coord,
    )


def test_networking_package_exports_all_epic25_symbols() -> None:
    expected_m3 = {
        "DisconnectCoordinator",
        "GameOverCoordinator",
        "ShutdownMode",
    }
    assert len(networking.__all__) == 29
    assert expected_m3.issubset(set(networking.__all__))
    for symbol in expected_m3:
        assert hasattr(networking, symbol)
    assert DisconnectCoordinator is networking.DisconnectCoordinator
    assert GameOverCoordinator is networking.GameOverCoordinator
    assert ShutdownMode is networking.ShutdownMode


def test_abrupt_so_linger_lobby_drop_promotes_host_and_keeps_server_alive() -> None:
    server, lobby, engine, router, _bc, _err, _dc, _go = _create_epic25_stack(
        min_players=2,
        max_players=4,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
    )
    assert isinstance(router.disconnect_coordinator, DisconnectCoordinator)
    assert isinstance(router.game_over_coordinator, GameOverCoordinator)

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")
            assert c1.is_host is True
            assert c2.is_host is False
            assert c3.is_host is False

            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            c2.poll_messages()
            c3.poll_messages()

            # Abrupt SO_LINGER RST drop of open-lobby host Alice
            assert c1._sock is not None
            _enable_rst_linger(c1._sock)
            c1._sock.close()

            lu_bob = _recv_until_type(c2, MessageType.LOBBY_UPDATE).payload
            lu_carol = _recv_until_type(c3, MessageType.LOBBY_UPDATE).payload
            expected_lobby = {
                "phase": "LOBBY",
                "host_id": "player-2",
                "players": [
                    {"player_id": "player-2", "username": "Bob", "is_host": True},
                    {"player_id": "player-3", "username": "Carol", "is_host": False},
                ],
                "min_players": 2,
                "max_players": 4,
                "game_name": "epic25-integration",
            }
            assert lu_bob == expected_lobby
            assert lu_carol == expected_lobby
            assert server.is_running is True
            assert lobby.host_id == "player-2"

            bob_conn = server.get_connection_by_player("player-2")
            assert bob_conn is not None and bob_conn.is_host is True

            # Promoted host Bob can start the game normally
            c2.send_start_game()
            s_bob = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            s_carol = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            assert s_bob["phase"] == "PLAYING"
            assert s_carol["phase"] == "PLAYING"
            assert s_bob["active_player_id"] == "player-2"
            assert engine.get_state().phase is GamePhase.PLAYING

    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_midgame_so_linger_drop_and_second_disconnect_forfeit_close() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, lobby, engine, _router, _bc, _err, _dc, go_coord = _create_epic25_stack(
        hands=hands,
        min_players=2,
        max_players=4,
        shutdown_mode=ShutdownMode.CLOSE,
        drain_delay=0.05,
        spy_engine=True,
    )
    assert isinstance(engine, _SpyEngine)

    server.start()
    try:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            c1.poll_messages()
            c2.poll_messages()
            c3.poll_messages()

            c1.send_start_game()
            init_a = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)
            assert init_a["active_player_id"] == "player-1"

            # 1. Abrupt SO_LINGER drop of active player Alice (player-1)
            assert c1._sock is not None
            _enable_rst_linger(c1._sock)
            c1._sock.close()

            assert _wait_until(lambda: engine.removed_players == ["player-1"])
            assert server.is_running is True
            assert lobby.phase is GamePhase.PLAYING

            st_bob = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            st_carol = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            expected_players = [
                {"player_id": "player-2", "username": "Bob", "card_count": 2, "is_active": True, "tags": []},
                {"player_id": "player-3", "username": "Carol", "card_count": 2, "is_active": False, "tags": []},
            ]
            assert st_bob["phase"] == "PLAYING"
            assert st_bob["active_player_id"] == "player-2"
            assert st_bob["players"] == expected_players
            assert st_bob["you"] == {
                "player_id": "player-2",
                "username": "Bob",
                "hand": [wire_card("b1"), wire_card("b2")],
                "available_actions": [
                    {"action_type": "play", "kind": "card_selection", "style": "primary",
                     "choice_id": None, "options": [], "label": "Play Card", "playable_card_ids": ["b1", "b2"],
                     "min_cards": 1, "max_cards": 2, "params_schema": None},
                    {"action_type": "pass", "kind": "simple", "style": "secondary",
                     "choice_id": None, "options": [], "label": "Pass", "playable_card_ids": [],
                     "min_cards": None, "max_cards": None, "params_schema": None},
                ],
            }
            assert st_carol["phase"] == "PLAYING"
            assert st_carol["active_player_id"] == "player-2"
            assert st_carol["players"] == expected_players
            assert st_carol["you"] == {
                "player_id": "player-3",
                "username": "Carol",
                "hand": [wire_card("c1"), wire_card("c2")],
                "available_actions": [],
            }
            # Hand secrecy preserved
            assert "c1" not in json.dumps(st_bob)
            assert "b1" not in json.dumps(st_carol)

            # 2. Remaining 2 players continue playing valid moves (and out-of-turn error works)
            c3.send_action("play", {"card_ids": ["c1"]})
            err = _recv_until_type(c3, MessageType.ERROR).payload
            assert err["code"] == "OUT_OF_TURN"

            c2.send_action("play", {"card_ids": ["b1"]})
            after_b1_bob = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            after_b1_carol = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            assert after_b1_bob["active_player_id"] == "player-3"
            assert after_b1_carol["active_player_id"] == "player-3"
            assert after_b1_bob["table"]["top_card"] == wire_card("b1")

            c3.send_action("play", {"card_ids": ["c1"]})
            after_c1_bob = _recv_until_type(c2, MessageType.STATE_UPDATE).payload
            after_c1_carol = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            assert after_c1_bob["active_player_id"] == "player-2"
            assert after_c1_carol["active_player_id"] == "player-2"
            assert after_c1_carol["table"]["top_card"] == wire_card("c1")

            # 3. Second disconnect drops below 2 players -> forfeit GAME_OVER + CLOSE shutdown
            assert c2._sock is not None
            _enable_rst_linger(c2._sock)
            c2._sock.close()

            go_carol = _recv_until_type(c3, MessageType.GAME_OVER).payload
            assert go_carol == {
                "phase": "FINISHED",
                "reason": "insufficient_players",
                "winner_id": "player-3",
                "winner_username": "Carol",
            }
            _wait_for_eof(c3)
            assert not c3.is_connected

        assert go_coord.wait_for_shutdown(timeout=3.0)
        assert not server.is_running
        assert lobby.phase is GamePhase.FINISHED
        assert engine.removed_players == ["player-1", "player-2"]
        assert go_coord.handled is True
        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_normal_win_game_over_and_clean_close_via_router_defaults() -> None:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        game_name="epic25-router-close",
    )
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby = LobbyManager(cfg)
    engine = FakeGameEngine(
        config=cfg,
        hands={"player-1": ["win-a"], "player-2": ["b1"]},
    )
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        shutdown_mode=ShutdownMode.CLOSE,
    )
    assert router.game_over_coordinator is not None
    assert router.disconnect_coordinator is not None
    assert router.game_over_coordinator.mode is ShutdownMode.CLOSE

    server.start()
    try:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            c1.send_action("play", {"card_ids": ["win-a"]})
            expected_go = {
                "phase": "FINISHED",
                "reason": "empty_hand",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert _recv_until_type(c1, MessageType.GAME_OVER).payload == expected_go
            assert _recv_until_type(c2, MessageType.GAME_OVER).payload == expected_go
            _wait_for_eof(c1)
            _wait_for_eof(c2)

        assert router.game_over_coordinator.wait_for_shutdown(timeout=3.0)
        assert not server.is_running
        assert lobby.phase is GamePhase.FINISHED
        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_multi_round_reset_mode_reuses_same_server_across_win_and_forfeit() -> None:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        game_name="epic25-reset",
    )
    created_engines: list[FakeGameEngine] = []

    def make_engine() -> FakeGameEngine:
        eng = FakeGameEngine(config=cfg, cards_per_player=1)
        created_engines.append(eng)
        return eng

    reset_events: list[FakeGameEngine] = []
    server = CardyServer(ServerConfig(host="127.0.0.1", port=0, socket_timeout=0.05))
    lobby = LobbyManager(cfg)
    initial_engine = make_engine()
    broadcaster = StateBroadcaster(server, lobby)
    go_coord = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=ShutdownMode.RESET,
        engine_factory=make_engine,
        on_reset=lambda eng: reset_events.append(eng),  # type: ignore[arg-type]
        drain_delay=0.05,
    )
    router = GameSessionRouter(
        server,
        initial_engine,
        lobby,
        broadcaster=broadcaster,
        game_over_coordinator=go_coord,
    )
    assert router.disconnect_coordinator is not None

    with server:
        # Round 1: Normal winning ACTION -> GAME_OVER -> RESET
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            s1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            c1.send_action("play", {"card_ids": [s1["you"]["hand"][0]["card_id"]]})

            go1 = _recv_until_type(c1, MessageType.GAME_OVER).payload
            go2 = _recv_until_type(c2, MessageType.GAME_OVER).payload
            assert go1["reason"] == "empty_hand"
            assert go1["winner_username"] == "Alice"
            assert go2 == go1
            _wait_for_eof(c1)
            _wait_for_eof(c2)

        assert _wait_until(lambda: len(reset_events) == 1)
        assert server.is_running is True
        assert lobby.phase is GamePhase.LOBBY
        assert lobby.player_count == 0
        assert go_coord.handled is False
        assert router.engine is created_engines[1]
        assert router.disconnect_coordinator.engine is created_engines[1]

        # Round 2: Abrupt SO_LINGER drop -> forfeit GAME_OVER -> RESET
        with CardyClient() as c3, CardyClient() as c4:
            c3.connect(server.host, server.port, "Carol")
            c4.connect(server.host, server.port, "Dave")
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            _recv_until_type(c4, MessageType.LOBBY_UPDATE)

            c3.send_start_game()
            _recv_until_type(c3, MessageType.STATE_UPDATE)
            _recv_until_type(c4, MessageType.STATE_UPDATE)

            assert c4._sock is not None
            _enable_rst_linger(c4._sock)
            c4._sock.close()

            go3 = _recv_until_type(c3, MessageType.GAME_OVER).payload
            assert go3["reason"] == "insufficient_players"
            assert go3["winner_username"] == "Carol"
            _wait_for_eof(c3)

        assert _wait_until(lambda: len(reset_events) == 2)
        assert server.is_running is True
        assert lobby.phase is GamePhase.LOBBY
        assert router.engine is created_engines[2]
        assert router.disconnect_coordinator.engine is created_engines[2]

        # Round 3: Fresh players play and win on the exact same server instance
        with CardyClient() as c5, CardyClient() as c6:
            c5.connect(server.host, server.port, "Eve")
            c6.connect(server.host, server.port, "Frank")
            _recv_until_type(c5, MessageType.LOBBY_UPDATE)
            _recv_until_type(c6, MessageType.LOBBY_UPDATE)

            c5.send_start_game()
            s5 = _recv_until_type(c5, MessageType.STATE_UPDATE).payload
            _recv_until_type(c6, MessageType.STATE_UPDATE)
            c5.send_action("play", {"card_ids": [s5["you"]["hand"][0]["card_id"]]})

            go5 = _recv_until_type(c5, MessageType.GAME_OVER).payload
            go6 = _recv_until_type(c6, MessageType.GAME_OVER).payload
            assert go5["winner_username"] == "Eve"
            assert go6 == go5
            _wait_for_eof(c5)
            _wait_for_eof(c6)

    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_router_serializes_play_action_vs_disconnect() -> None:
    """Verify router._lock serializes ACTION vs DisconnectCoordinator.remove_player."""
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
        "player-3": ["c1", "c2"],
    }
    server, lobby, engine, _router, _bc, _err, _dc, _go = _create_epic25_stack(
        hands=hands,
        min_players=2,
        max_players=4,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
        spy_engine=True,
    )
    assert isinstance(engine, _SpyEngine)

    with server:
        with CardyClient() as c1, CardyClient() as c2, CardyClient() as c3:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            c3.connect(server.host, server.port, "Carol")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            _recv_until_type(c3, MessageType.STATE_UPDATE)

            # Concurrently issue ACTION from Alice and drop Carol via RST
            barrier = threading.Barrier(2)

            def _play() -> None:
                barrier.wait(timeout=3.0)
                c1.send_action("play", {"card_ids": ["a1"]})

            def _drop() -> None:
                barrier.wait(timeout=3.0)
                assert c3._sock is not None
                _enable_rst_linger(c3._sock)
                c3._sock.close()

            t_play = threading.Thread(target=_play)
            t_drop = threading.Thread(target=_drop)
            t_play.start()
            t_drop.start()
            t_play.join(timeout=5.0)
            t_drop.join(timeout=5.0)

            assert _wait_until(lambda: len(engine.removed_players) == 1)
            assert _wait_until(lambda: len(engine.handled_actions) == 1)
            assert engine.max_concurrent_calls == 1
            assert lobby.phase is GamePhase.PLAYING

    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_reset_session_snapshots_connections_before_drain_delay() -> None:
    """Verify reset_session() does not disconnect clients arriving during drain_delay."""
    server, lobby, _engine, router, _bc, _err, _dc, go_coord = _create_epic25_stack(
        min_players=2,
        max_players=4,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
    )
    fresh_engine = FakeGameEngine(config=lobby.config, cards_per_player=1)

    with server:
        with CardyClient() as r1_client:
            r1_client.connect(server.host, server.port, "Round1Leftover")
            assert _wait_until(lambda: server.connection_count == 1)

            reset_thread = threading.Thread(
                target=lambda: go_coord.reset_session(
                    new_engine=fresh_engine,
                    drain_delay=0.25,
                )
            )
            reset_thread.start()
            time.sleep(0.05)

            # Connect a new Round-2 raw TCP client during the 0.25s drain_delay window
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(3.0)
            sock.connect((server.host, server.port))
            try:
                assert _wait_until(lambda: server.connection_count == 2)
                reset_thread.join(timeout=5.0)
                _wait_for_eof(r1_client)
                assert router.engine is fresh_engine
                assert router.disconnect_coordinator is not None
                assert router.disconnect_coordinator.engine is fresh_engine
                # Round-2 socket survived reset_session() and can now JOIN cleanly
                assert server.connection_count == 1
                reader = FrameReader()
                send_message(sock, make_message(MessageType.JOIN, {"username": "Round2Player"}))
                welcome = reader.recv_message(sock)
                assert welcome is not None and welcome["type"] == "WELCOME"
                assert welcome["payload"]["username"] == "Round2Player"
            finally:
                sock.close()

    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)

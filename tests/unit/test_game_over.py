"""Unit tests for GAME_OVER handling and session shutdown/reset (Issue #28)."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GamePhase
from cardy.networking.broadcaster import StateBroadcaster
from cardy.networking.client import CardyClient
from cardy.networking.disconnect import DisconnectCoordinator
from cardy.networking.lobby import LobbyManager
from cardy.networking.router import GameSessionRouter
from cardy.networking.server import CardyServer
from cardy.networking.shutdown import GameOverCoordinator, ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from tests.doubles.fake_engine import (
    FakeGameEngine,
    FakeGameState,
    FakeHand,
    FakePlayer,
    FakeTable,
)


def _wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    """Poll *predicate* until truthy or *timeout* expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _recv_until_type(
    client: CardyClient, msg_type: MessageType, timeout: float = 3.0
) -> WireMessage:
    """Wait for the next wire message of *msg_type* on *client*."""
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
        f"Timed out waiting for {msg_type.value} on client {client.player_id}"
    )


def _wait_for_eof(client: CardyClient, timeout: float = 3.0) -> None:
    """Drain any remaining messages and assert *client* reaches clean EOF."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        item = client.receive(timeout=remaining)
        if item is None and not client.is_connected:
            return
    raise AssertionError(f"Client {client.player_id} did not reach EOF within {timeout}s")


def _active_cardy_threads() -> list[threading.Thread]:
    """Return any currently alive threads spawned by cardy server/client/shutdown."""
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


def _make_session(
    *,
    hands: dict[str, list[str]] | None = None,
    cards_per_player: int = 2,
    mode: ShutdownMode = ShutdownMode.CLOSE,
    engine_factory: Any = None,
    on_reset: Any = None,
    drain_delay: float = 0.05,
) -> tuple[
    GameConfig,
    CardyServer,
    FakeGameEngine,
    LobbyManager,
    GameSessionRouter,
    StateBroadcaster,
    DisconnectCoordinator,
    GameOverCoordinator,
]:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=cards_per_player,
        min_players=2,
        max_players=4,
        game_name="gameover-test",
    )
    server = CardyServer(socket_timeout=0.05)
    engine = FakeGameEngine(config=cfg, hands=hands, cards_per_player=cards_per_player)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, engine, lobby)
    broadcaster = StateBroadcaster(server, lobby)
    broadcaster.attach_to_router(router)

    coordinator = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=mode,
        engine_factory=engine_factory,
        on_reset=on_reset,
        drain_delay=drain_delay,
    )
    coordinator.attach_to_router(router)

    disconnect_coord = DisconnectCoordinator(
        server,
        lobby,
        engine,
        broadcaster,
        game_over_handler=coordinator.handle_game_over,
    )
    disconnect_coord.attach_to_router(router)

    return cfg, server, engine, lobby, router, broadcaster, disconnect_coord, coordinator


# ---------------------------------------------------------------------------
# Validation & Configuration
# ---------------------------------------------------------------------------


def test_constructor_and_setter_validation() -> None:
    cfg = GameConfig(deck_size=52, initial_hand_size=2, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    lobby = LobbyManager(cfg)
    broadcaster = StateBroadcaster(server, lobby)

    with pytest.raises(ValueError, match="server"):
        GameOverCoordinator(None, lobby, broadcaster)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="lobby"):
        GameOverCoordinator(server, None, broadcaster)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="broadcaster"):
        GameOverCoordinator(server, lobby, None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="ShutdownMode"):
        GameOverCoordinator(server, lobby, broadcaster, mode="INVALID_MODE")
    with pytest.raises(ValueError, match="mode"):
        GameOverCoordinator(server, lobby, broadcaster, mode=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="engine_factory"):
        GameOverCoordinator(
            server, lobby, broadcaster, engine_factory="not-callable"  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="on_reset"):
        GameOverCoordinator(
            server, lobby, broadcaster, on_reset="not-callable"  # type: ignore[arg-type]
        )
    for bad_delay in (-0.1, True, float("nan"), float("inf"), "0.05"):
        with pytest.raises(ValueError, match="drain_delay"):
            GameOverCoordinator(
                server, lobby, broadcaster, drain_delay=bad_delay  # type: ignore[arg-type]
            )

    coord = GameOverCoordinator(server, lobby, broadcaster, mode="KEEP_OPEN", drain_delay=0)
    assert coord.server is server
    assert coord.lobby is lobby
    assert coord.broadcaster is broadcaster
    assert coord.mode is ShutdownMode.KEEP_OPEN
    assert coord.drain_delay == 0.0
    assert coord.handled is False
    assert coord.last_result is None

    coord.set_mode(ShutdownMode.RESET)
    assert coord.mode is ShutdownMode.RESET
    with pytest.raises(ValueError, match="ShutdownMode"):
        coord.set_mode("BOGUS")

    with pytest.raises(ValueError, match="router"):
        coord.attach_to_router(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="result"):
        coord.handle_game_over(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Normal Win -> CLOSE Mode
# ---------------------------------------------------------------------------


def test_winning_play_broadcasts_game_over_and_cleanly_closes_server() -> None:
    hands = {
        "player-1": ["last-card"],
        "player-2": ["b1", "b2"],
    }
    _cfg, server, _engine, lobby, _router, _broadcaster, _disc, coord = _make_session(
        hands=hands,
        mode=ShutdownMode.CLOSE,
        drain_delay=0.05,
    )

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

            # Winning move empties Alice's hand -> GAME_OVER triggered from server handler thread
            c1.send_action("play", {"card_ids": ["last-card"]})

            go1 = _recv_until_type(c1, MessageType.GAME_OVER)
            go2 = _recv_until_type(c2, MessageType.GAME_OVER)
            expected_payload = {
                "phase": "FINISHED",
                "reason": "empty_hand",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            assert go1.payload == expected_payload
            assert go2.payload == expected_payload

            # Clients cleanly receive EOF without hanging/deadlock
            _wait_for_eof(c1)
            _wait_for_eof(c2)
            assert not c1.is_connected
            assert not c2.is_connected

        assert coord.wait_for_shutdown(timeout=3.0)
        assert not server.is_running
        assert lobby.phase is GamePhase.FINISHED
        assert coord.handled is True
        assert coord.last_result is not None
        assert coord.last_result.winner_id == "player-1"
        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


# ---------------------------------------------------------------------------
# RESET Mode -> Multi-Round Reuse
# ---------------------------------------------------------------------------


def test_reset_mode_resets_lobby_engine_and_connections_for_new_round() -> None:
    created_engines: list[FakeGameEngine] = []
    on_reset_calls: list[FakeGameEngine] = []

    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        game_name="reset-test",
    )

    def make_engine() -> FakeGameEngine:
        eng = FakeGameEngine(config=cfg, cards_per_player=1)
        created_engines.append(eng)
        return eng

    server = CardyServer(socket_timeout=0.05)
    initial_engine = make_engine()
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, initial_engine, lobby)
    broadcaster = StateBroadcaster(server, lobby)
    broadcaster.attach_to_router(router)

    disconnect_coord = DisconnectCoordinator(server, lobby, initial_engine, broadcaster)

    def handle_reset(new_eng: Any) -> None:
        on_reset_calls.append(new_eng)
        disconnect_coord.set_engine(new_eng)

    coord = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=ShutdownMode.RESET,
        engine_factory=make_engine,
        on_reset=handle_reset,
        drain_delay=0.05,
    )
    coord.attach_to_router(router)
    disconnect_coord.attach_to_router(router, game_over_handler=coord.handle_game_over)

    with server:
        # Round 1
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            s1 = _recv_until_type(c1, MessageType.STATE_UPDATE).payload
            _recv_until_type(c2, MessageType.STATE_UPDATE)
            alice_card = s1["you"]["hand"][0]["card_id"]

            c1.send_action("play", {"card_ids": [alice_card]})
            go1 = _recv_until_type(c1, MessageType.GAME_OVER).payload
            go2 = _recv_until_type(c2, MessageType.GAME_OVER).payload
            assert go1["winner_username"] == "Alice"
            assert go2["winner_username"] == "Alice"
            assert go1["reason"] == "empty_hand"

            # Old round sockets close cleanly so clients see EOF
            _wait_for_eof(c1)
            _wait_for_eof(c2)

        # Server remains running with reset lobby & swapped fresh engine
        assert _wait_until(lambda: len(on_reset_calls) == 1)
        assert server.is_running is True
        assert server.connection_count == 0
        assert lobby.phase is GamePhase.LOBBY
        assert lobby.player_count == 0
        assert coord.handled is False
        assert len(created_engines) == 2
        new_engine = created_engines[1]
        assert on_reset_calls == [new_engine]
        assert router.engine is new_engine
        assert disconnect_coord.engine is new_engine

        # Round 2 immediately playable on the exact same server
        with CardyClient() as c3, CardyClient() as c4:
            c3.connect(server.host, server.port, "Carol")
            c4.connect(server.host, server.port, "Dave")
            assert c3.is_host is True
            assert c4.is_host is False

            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            _recv_until_type(c4, MessageType.LOBBY_UPDATE)

            c3.send_start_game()
            s3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            _recv_until_type(c4, MessageType.STATE_UPDATE)
            carol_card = s3["you"]["hand"][0]["card_id"]

            c3.send_action("play", {"card_ids": [carol_card]})
            go3 = _recv_until_type(c3, MessageType.GAME_OVER).payload
            go4 = _recv_until_type(c4, MessageType.GAME_OVER).payload
            assert go3["winner_username"] == "Carol"
            assert go4["winner_username"] == "Carol"
            _wait_for_eof(c3)
            _wait_for_eof(c4)

        assert _wait_until(lambda: len(on_reset_calls) == 2)
        assert server.is_running is True
        assert lobby.phase is GamePhase.LOBBY
        assert coord.handled is False

    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


# ---------------------------------------------------------------------------
# KEEP_OPEN Mode + Explicit close_session() / reset_session()
# ---------------------------------------------------------------------------


def test_keep_open_mode_leaves_session_open_until_explicit_close_or_reset() -> None:
    hands = {
        "player-1": ["a1"],
        "player-2": ["b1"],
    }
    cfg, server, _engine, lobby, router, _broadcaster, _disc, coord = _make_session(
        hands=hands,
        mode=ShutdownMode.KEEP_OPEN,
        drain_delay=0.01,
    )

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            c1.send_action("play", {"card_ids": ["a1"]})
            assert _recv_until_type(c1, MessageType.GAME_OVER).payload["winner_id"] == "player-1"
            assert _recv_until_type(c2, MessageType.GAME_OVER).payload["winner_id"] == "player-1"

            # Server and client connections stay open in FINISHED phase
            time.sleep(0.08)
            assert server.is_running is True
            assert lobby.phase is GamePhase.FINISHED
            assert c1.is_connected is True
            assert c2.is_connected is True

            # Explicit reset_session swaps in supplied engine & resets lobby
            fresh_engine = FakeGameEngine(config=cfg, cards_per_player=1)
            returned = coord.reset_session(new_engine=fresh_engine)
            assert returned is fresh_engine
            assert router.engine is fresh_engine
            assert lobby.phase is GamePhase.LOBBY
            assert coord.handled is False
            assert server.is_running is True
            _wait_for_eof(c1)
            _wait_for_eof(c2)

        # Explicit close_session stops the server
        coord.close_session()
        assert server.is_running is False


# ---------------------------------------------------------------------------
# Idempotency (Sequential & Concurrent)
# ---------------------------------------------------------------------------


def test_handle_game_over_is_idempotent_sequentially_and_concurrently() -> None:
    cfg = GameConfig(deck_size=52, initial_hand_size=2, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    lobby = LobbyManager(cfg)
    broadcaster = StateBroadcaster(server, lobby)

    broadcast_calls: list[tuple[EngineResult, Any]] = []
    orig_broadcast = broadcaster.broadcast_game_over

    def spy_broadcast(result: EngineResult, state: Any = None) -> int:
        broadcast_calls.append((result, state))
        return orig_broadcast(result, state)

    broadcaster.broadcast_game_over = spy_broadcast  # type: ignore[method-assign]

    coord = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=ShutdownMode.KEEP_OPEN,
        drain_delay=0.0,
    )

    state = FakeGameState(
        phase=GamePhase.FINISHED,
        players=(
            FakePlayer("player-1", "Alice", FakeHand([])),
            FakePlayer("player-2", "Bob", FakeHand([])),
        ),
        table=FakeTable(),
        active_player_id=None,
        winner_id="player-1",
    )
    result = EngineResult(
        state=state,
        game_over=True,
        winner_id="player-1",
        reason="empty_hand",
    )

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            lobby.register_player("conn-1", "Alice")
            lobby.register_player("conn-2", "Bob")
            lobby.mark_started()
            c1.poll_messages()
            c2.poll_messages()

            # Concurrent triggers via __call__ and handle_game_over
            worker_count = 6
            barrier = threading.Barrier(worker_count)
            errors: list[BaseException] = []

            def _trigger(idx: int) -> None:
                try:
                    barrier.wait(timeout=3.0)
                    if idx % 2 == 0:
                        coord(result)
                    else:
                        coord.handle_game_over(result)
                except BaseException as exc:  # pragma: no cover - diagnostic capture
                    errors.append(exc)

            threads = [
                threading.Thread(target=_trigger, args=(i,))
                for i in range(worker_count)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            assert not errors
            # Sequential duplicate call
            coord.handle_game_over(result)

            assert len(broadcast_calls) == 1
            assert lobby.phase is GamePhase.FINISHED
            assert _recv_until_type(c1, MessageType.GAME_OVER).payload["winner_id"] == "player-1"
            assert _recv_until_type(c2, MessageType.GAME_OVER).payload["winner_id"] == "player-1"
            time.sleep(0.08)
            assert [m for m in c1.poll_messages() if m.type is MessageType.GAME_OVER] == []
            assert [m for m in c2.poll_messages() if m.type is MessageType.GAME_OVER] == []


# ---------------------------------------------------------------------------
# Disconnect-Induced GAME_OVER + No Thread Deadlocks/Leaks
# ---------------------------------------------------------------------------


def test_disconnect_induced_game_over_broadcasts_and_closes_without_deadlock() -> None:
    hands = {
        "player-1": ["a1", "a2"],
        "player-2": ["b1", "b2"],
    }
    _cfg, server, _engine, lobby, _router, _broadcaster, _disc, coord = _make_session(
        hands=hands,
        mode=ShutdownMode.CLOSE,
        drain_delay=0.05,
    )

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

            # Bob disconnects mid-game -> DisconnectCoordinator -> remove_player -> GAME_OVER
            c2.close()

            go1 = _recv_until_type(c1, MessageType.GAME_OVER)
            assert go1.payload == {
                "phase": "FINISHED",
                "reason": "insufficient_players",
                "winner_id": "player-1",
                "winner_username": "Alice",
            }
            _wait_for_eof(c1)

        assert coord.wait_for_shutdown(timeout=3.0)
        assert not server.is_running
        assert lobby.phase is GamePhase.FINISHED
        assert coord.handled is True
        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_direct_disconnect_result_with_state_override_resolves_winner_username() -> None:
    cfg = GameConfig(deck_size=52, initial_hand_size=2, min_players=2, max_players=4)
    server = CardyServer(socket_timeout=0.05)
    lobby = LobbyManager(cfg)
    broadcaster = StateBroadcaster(server, lobby)
    coord = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=ShutdownMode.CLOSE,
        drain_delay=0.05,
    )

    empty_state = FakeGameState(
        phase=GamePhase.FINISHED,
        players=(),
        table=FakeTable(),
        active_player_id=None,
        winner_id="player-2",
    )
    override_state = FakeGameState(
        phase=GamePhase.FINISHED,
        players=(FakePlayer("player-2", "BobWinner", FakeHand([])),),
        table=FakeTable(),
        active_player_id=None,
        winner_id="player-2",
    )
    result = EngineResult(
        state=empty_state,
        game_over=True,
        winner_id="player-2",
        reason="forfeit",
    )

    server.start()
    try:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "BobWinner")
            lobby.register_player("conn-1", "Alice")
            lobby.register_player("conn-2", "BobWinner")
            lobby.mark_started()

            # Trigger directly from main thread (non-server thread path)
            coord.handle_game_over(result, state=override_state)

            assert not server.is_running
            assert lobby.phase is GamePhase.FINISHED
            assert _recv_until_type(c1, MessageType.GAME_OVER).payload == {
                "phase": "FINISHED",
                "reason": "forfeit",
                "winner_id": "player-2",
                "winner_username": "BobWinner",
            }
            assert _recv_until_type(c2, MessageType.GAME_OVER).payload == {
                "phase": "FINISHED",
                "reason": "forfeit",
                "winner_id": "player-2",
                "winner_username": "BobWinner",
            }
            _wait_for_eof(c1)
            _wait_for_eof(c2)

        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_simultaneous_client_close_during_play_card_game_over_has_no_deadlock() -> None:
    """Stress test: winning client closes right after a play while loser also closes."""
    hands = {
        "player-1": ["win-card"],
        "player-2": ["b1"],
        "player-3": ["c1"],
    }
    _cfg, server, _engine, lobby, _router, _broadcaster, _disc, coord = _make_session(
        hands=hands,
        mode=ShutdownMode.CLOSE,
        drain_delay=0.05,
    )

    server.start()
    try:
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

            c1.send_action("play", {"card_ids": ["win-card"]})
            # Immediately disconnect c2 concurrently with server's GAME_OVER shutdown
            c2.close()

            assert _recv_until_type(c1, MessageType.GAME_OVER).payload["winner_id"] == "player-1"
            assert _recv_until_type(c3, MessageType.GAME_OVER).payload["winner_id"] == "player-1"
            _wait_for_eof(c1)
            _wait_for_eof(c3)

        assert coord.wait_for_shutdown(timeout=3.0)
        assert not server.is_running
        assert lobby.phase is GamePhase.FINISHED
        assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
    finally:
        if server.is_running:
            server.stop()


def test_disconnect_induced_game_over_in_reset_mode_allows_new_round() -> None:
    cfg = GameConfig(
        deck_size=52,
        initial_hand_size=1,
        min_players=2,
        max_players=4,
        game_name="disconnect-reset-test",
    )
    server = CardyServer(socket_timeout=0.05)
    engine1 = FakeGameEngine(config=cfg, cards_per_player=1)
    lobby = LobbyManager(cfg)
    router = GameSessionRouter(server, engine1, lobby)
    broadcaster = StateBroadcaster(server, lobby)
    broadcaster.attach_to_router(router)
    disconnect_coord = DisconnectCoordinator(server, lobby, engine1, broadcaster)

    engines: list[FakeGameEngine] = [engine1]

    def make_engine() -> FakeGameEngine:
        eng = FakeGameEngine(config=cfg, cards_per_player=1)
        engines.append(eng)
        return eng

    coord = GameOverCoordinator(
        server,
        lobby,
        broadcaster,
        mode=ShutdownMode.RESET,
        engine_factory=make_engine,
        on_reset=disconnect_coord.set_engine,
        drain_delay=0.05,
    )
    coord.attach_to_router(router)
    disconnect_coord.attach_to_router(router, game_over_handler=coord.handle_game_over)

    with server:
        with CardyClient() as c1, CardyClient() as c2:
            c1.connect(server.host, server.port, "Alice")
            c2.connect(server.host, server.port, "Bob")
            _recv_until_type(c1, MessageType.LOBBY_UPDATE)
            _recv_until_type(c2, MessageType.LOBBY_UPDATE)

            c1.send_start_game()
            _recv_until_type(c1, MessageType.STATE_UPDATE)
            _recv_until_type(c2, MessageType.STATE_UPDATE)

            c2.close()
            go1 = _recv_until_type(c1, MessageType.GAME_OVER)
            assert go1.payload["reason"] == "insufficient_players"
            assert go1.payload["winner_username"] == "Alice"
            _wait_for_eof(c1)

        assert _wait_until(lambda: len(engines) == 2 and lobby.phase is GamePhase.LOBBY)
        assert server.is_running is True
        assert coord.handled is False
        assert router.engine is engines[1]
        assert disconnect_coord.engine is engines[1]

        # Fresh players join and play a full round after disconnect reset
        with CardyClient() as c3, CardyClient() as c4:
            c3.connect(server.host, server.port, "Carol")
            c4.connect(server.host, server.port, "Dave")
            _recv_until_type(c3, MessageType.LOBBY_UPDATE)
            _recv_until_type(c4, MessageType.LOBBY_UPDATE)

            c3.send_start_game()
            s3 = _recv_until_type(c3, MessageType.STATE_UPDATE).payload
            _recv_until_type(c4, MessageType.STATE_UPDATE)
            c3.send_action("play", {"card_ids": [s3["you"]["hand"][0]["card_id"]]})
            assert _recv_until_type(c3, MessageType.GAME_OVER).payload["winner_username"] == "Carol"
            assert _recv_until_type(c4, MessageType.GAME_OVER).payload["winner_username"] == "Carol"
            _wait_for_eof(c3)
            _wait_for_eof(c4)

    assert _wait_until(lambda: len(_active_cardy_threads()) == 0)


def test_wait_for_shutdown_immediately_after_clients_receive_game_over_across_repetitions() -> None:
    """Regression test: wait_for_shutdown must wait even if called right on GAME_OVER receipt."""
    for idx in range(12):
        hands = {
            "player-1": ["win-card"],
            "player-2": ["b1"],
        }
        _cfg, server, _engine, lobby, _router, _broadcaster, _disc, coord = _make_session(
            hands=hands,
            mode=ShutdownMode.CLOSE,
            drain_delay=0.05,
        )

        server.start()
        try:
            with CardyClient() as c1, CardyClient() as c2:
                c1.connect(server.host, server.port, f"Alice{idx}")
                c2.connect(server.host, server.port, f"Bob{idx}")
                _recv_until_type(c1, MessageType.LOBBY_UPDATE)
                _recv_until_type(c2, MessageType.LOBBY_UPDATE)

                c1.send_start_game()
                _recv_until_type(c1, MessageType.STATE_UPDATE)
                _recv_until_type(c2, MessageType.STATE_UPDATE)

                c1.send_action("play", {"card_ids": ["win-card"]})
                go1 = _recv_until_type(c1, MessageType.GAME_OVER)
                go2 = _recv_until_type(c2, MessageType.GAME_OVER)
                assert go1.payload["winner_id"] == "player-1"
                assert go2.payload["winner_id"] == "player-1"

                # Call wait_for_shutdown IMMEDIATELY without waiting for EOF or sleeping
                assert coord.wait_for_shutdown(timeout=5.0) is True
                assert server.is_running is False
                assert lobby.phase is GamePhase.FINISHED
                assert coord.handled is True

            assert _wait_until(lambda: len(_active_cardy_threads()) == 0)
        finally:
            if server.is_running:
                server.stop()

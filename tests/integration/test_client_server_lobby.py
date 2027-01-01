"""Integration tests for Epic #16: Client-Server Architecture, Connections & Lobby.

Exercises real localhost TCP multi-client flows combining:
- ``CardyServer`` (127.0.0.1 + ephemeral port)
- ``CardyClient`` (concurrent connections, IP/port/username/host_token)
- ``LobbyManager`` (player registration, connected list, host reassignment)
- ``GameSessionRouter`` + ``FakeGameEngine`` (START_GAME & ACTION routing)
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable

import pytest

import cardy.networking as networking
from cardy.contracts.config import GameConfig
from cardy.contracts.engine import EngineResult, GamePhase, GameStateProtocol
from cardy.networking import (
    CardyClient,
    CardyServer,
    ClientConnection,
    ClientError,
    ClientValidationError,
    ConnectionClosedError,
    DisconnectHandler,
    ErrorNotifier,
    GameOverNotifier,
    GameSessionRouter,
    LobbyError,
    LobbyManager,
    LobbyPlayer,
    MessageHandler,
    ServerConfig,
    StateNotifier,
)
from cardy.protocol.framing import FrameReader, send_message
from cardy.protocol.messages import MessageType, WireMessage, make_message
from tests.doubles.fake_engine import FakeGameEngine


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
            continue
        if msg.type is msg_type:
            return msg
    raise AssertionError(
        f"Timed out waiting for {msg_type.value} on client {client.player_id!r}."
    )


def _create_epic16_stack(
    *,
    min_players: int = 2,
    max_players: int = 4,
    initial_hand_size: int = 3,
    host_token: str | None = None,
    hands: dict[str, list[str]] | None = None,
    state_notifier: StateNotifier | None = None,
    error_notifier: ErrorNotifier | None = None,
    game_over_notifier: GameOverNotifier | None = None,
    disconnect_handler: DisconnectHandler | None = None,
) -> tuple[CardyServer, LobbyManager, FakeGameEngine, GameSessionRouter]:
    config = GameConfig(
        deck_size=52,
        initial_hand_size=initial_hand_size,
        min_players=min_players,
        max_players=max_players,
        game_name="epic16-integration",
    )
    server_cfg = ServerConfig(
        host="127.0.0.1",
        port=0,
        socket_timeout=0.05,
        host_token=host_token,
    )
    server = CardyServer(server_cfg)
    lobby = LobbyManager(config, host_token=host_token)
    engine = FakeGameEngine(config=config, hands=hands, cards_per_player=initial_hand_size)
    router = GameSessionRouter(
        server,
        engine,
        lobby,
        state_notifier=state_notifier,
        error_notifier=error_notifier,
        game_over_notifier=game_over_notifier,
        disconnect_handler=disconnect_handler,
    )
    return server, lobby, engine, router


def test_networking_package_exports_all_epic16_symbols() -> None:
    expected = {
        "CardyClient",
        "CardyServer",
        "ClientConnection",
        "ClientError",
        "ClientValidationError",
        "ConnectionClosedError",
        "DisconnectHandler",
        "ErrorNotifier",
        "GameOverNotifier",
        "GameSessionRouter",
        "LobbyError",
        "LobbyManager",
        "LobbyPlayer",
        "MessageHandler",
        "ServerConfig",
        "StateNotifier",
    }
    assert expected.issubset(set(networking.__all__))
    for symbol in expected:
        assert hasattr(networking, symbol)
    # Smoke-check imported aliases match package attributes
    assert CardyServer is networking.CardyServer
    assert CardyClient is networking.CardyClient
    assert ClientConnection is networking.ClientConnection
    assert ClientValidationError is networking.ClientValidationError
    assert ConnectionClosedError is networking.ConnectionClosedError
    assert DisconnectHandler is networking.DisconnectHandler
    assert ErrorNotifier is networking.ErrorNotifier
    assert GameOverNotifier is networking.GameOverNotifier
    assert GameSessionRouter is networking.GameSessionRouter
    assert LobbyError is networking.LobbyError
    assert LobbyManager is networking.LobbyManager
    assert LobbyPlayer is networking.LobbyPlayer
    assert MessageHandler is networking.MessageHandler
    assert StateNotifier is networking.StateNotifier


def test_concurrent_clients_connect_over_localhost_tcp_and_sync_lobby() -> None:
    server, lobby, _engine, _router = _create_epic16_stack(min_players=2, max_players=4)
    with server:
        assert server.host == "127.0.0.1"
        assert server.port > 0

        num_clients = 4
        barrier = threading.Barrier(num_clients)
        clients = [CardyClient() for _ in range(num_clients)]
        welcomes: list[WireMessage] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def connect_worker(idx: int, client: CardyClient) -> None:
            try:
                barrier.wait(timeout=3.0)
                welcome = client.connect("127.0.0.1", server.port, f"Player{idx + 1}")
                with lock:
                    welcomes.append(welcome)
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=connect_worker, args=(i, clients[i]))
            for i in range(num_clients)
        ]
        try:
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            assert not errors
            assert len(welcomes) == num_clients
            assert server.connection_count == num_clients
            assert lobby.player_count == num_clients

            # Exactly one host assigned atomically; all player IDs and usernames unique
            host_clients = [c for c in clients if c.is_host]
            assert len(host_clients) == 1
            assert lobby.host_id == host_clients[0].player_id
            assert len({c.player_id for c in clients}) == num_clients
            assert {c.username for c in clients} == {
                "Player1",
                "Player2",
                "Player3",
                "Player4",
            }

            # Every client eventually sees the full 4-player LOBBY_UPDATE
            expected_players = [p.to_dict() for p in lobby.list_players()]
            for client in clients:
                matched = False
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    msg = client.receive(timeout=0.2)
                    if (
                        msg is not None
                        and msg.type is MessageType.LOBBY_UPDATE
                        and len(msg.payload["players"]) == num_clients
                    ):
                        assert msg.payload["host_id"] == lobby.host_id
                        assert msg.payload["players"] == expected_players
                        assert msg.payload["phase"] == "LOBBY"
                        matched = True
                        break
                assert matched, f"Client {client.player_id} missed full LOBBY_UPDATE."
        finally:
            for client in clients:
                client.close()

        assert _wait_until(lambda: lobby.player_count == 0)


def test_host_token_authentication_over_real_tcp_connections() -> None:
    server, lobby, _engine, _router = _create_epic16_stack(
        min_players=2, max_players=4, host_token="secret-host-42"
    )
    with server:
        with CardyClient() as guest, CardyClient() as wrong_token, CardyClient() as host, CardyClient() as second_host:
            # Guest joins first without host_token -> is_host=False, lobby.host_id is None
            w_guest = guest.connect("127.0.0.1", server.port, "GuestOne")
            assert w_guest.payload["is_host"] is False
            assert guest.is_host is False
            assert lobby.host_id is None
            l1 = _recv_until_type(guest, MessageType.LOBBY_UPDATE)
            assert l1.payload["host_id"] is None

            # Wrong host_token rejected cleanly
            with pytest.raises(ClientError) as bad_tok_exc:
                wrong_token.connect(
                    "127.0.0.1", server.port, "Intruder", host_token="wrong-token"
                )
            assert bad_tok_exc.value.code == "INVALID_HOST_TOKEN"
            assert not wrong_token.is_connected

            # Real host joins with valid host_token -> promoted & broadcast to all
            w_host = host.connect(
                "127.0.0.1", server.port, "HostAlice", host_token="secret-host-42"
            )
            assert w_host.payload["is_host"] is True
            assert host.is_host is True
            assert lobby.host_id == host.player_id

            l_guest = _recv_until_type(guest, MessageType.LOBBY_UPDATE)
            l_host = _recv_until_type(host, MessageType.LOBBY_UPDATE)
            assert l_guest.payload["host_id"] == host.player_id
            assert l_host.payload["host_id"] == host.player_id
            assert [p["username"] for p in l_host.payload["players"]] == [
                "GuestOne",
                "HostAlice",
            ]

            # Second client attempting to reuse host_token is rejected
            with pytest.raises(ClientError) as dup_host_exc:
                second_host.connect(
                    "127.0.0.1", server.port, "SecondHost", host_token="secret-host-42"
                )
            assert dup_host_exc.value.code == "HOST_ALREADY_EXISTS"


def test_lobby_join_leave_broadcasts_and_host_reassignment() -> None:
    server, lobby, engine, _router = _create_epic16_stack(min_players=2, max_players=4)
    with server:
        with CardyClient() as alice, CardyClient() as bob, CardyClient() as charlie:
            alice.connect("127.0.0.1", server.port, "Alice")
            assert alice.is_host is True
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)

            bob.connect("127.0.0.1", server.port, "Bob")
            assert bob.is_host is False
            u_alice = _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            u_bob = _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            assert [p["username"] for p in u_alice.payload["players"]] == ["Alice", "Bob"]
            assert u_bob.payload == u_alice.payload

            charlie.connect("127.0.0.1", server.port, "Charlie")
            assert charlie.is_host is False
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            _recv_until_type(charlie, MessageType.LOBBY_UPDATE)

            # Host Alice leaves cleanly -> Bob becomes host and all receive LOBBY_UPDATE
            alice.close()

            after_bob = _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            after_charlie = _recv_until_type(charlie, MessageType.LOBBY_UPDATE)
            assert after_bob.payload == after_charlie.payload
            assert after_bob.payload["host_id"] == bob.player_id
            assert after_bob.payload["players"] == [
                {"player_id": bob.player_id, "username": "Bob", "is_host": True},
                {"player_id": charlie.player_id, "username": "Charlie", "is_host": False},
            ]
            assert lobby.host_id == bob.player_id
            bob_conn = server.get_connection_by_player(bob.player_id or "")
            assert bob_conn is not None and bob_conn.is_host is True

            # Non-host Charlie cannot START_GAME
            charlie.send_start_game()
            err_msg = _recv_until_type(charlie, MessageType.ERROR)
            assert err_msg.payload["code"] == "NOT_HOST"
            assert lobby.phase is GamePhase.LOBBY
            assert engine.get_state().phase is GamePhase.LOBBY

            # Reassigned host Bob CAN START_GAME
            bob.send_start_game()
            s_bob = _recv_until_type(bob, MessageType.STATE_UPDATE)
            s_charlie = _recv_until_type(charlie, MessageType.STATE_UPDATE)
            assert s_bob.payload["phase"] == "PLAYING"
            assert s_charlie.payload["phase"] == "PLAYING"
            assert s_bob.payload["active_player_id"] == bob.player_id
            assert lobby.phase is GamePhase.PLAYING
            assert engine.get_state().phase is GamePhase.PLAYING


def test_unexpected_socket_drop_in_lobby_updates_remaining_players() -> None:
    server, lobby, _engine, _router = _create_epic16_stack(min_players=2, max_players=4)
    with server:
        with CardyClient() as alice:
            alice.connect("127.0.0.1", server.port, "Alice")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)

            # Connect Bob via raw socket, perform JOIN, then abruptly close TCP without LEAVE
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.settimeout(3.0)
            raw_sock.connect(("127.0.0.1", server.port))
            try:
                reader = FrameReader()
                send_message(raw_sock, make_message(MessageType.JOIN, {"username": "DropBob"}))
                welcome = reader.recv_message(raw_sock)
                assert welcome is not None and welcome["type"] == "WELCOME"

                join_broadcast = _recv_until_type(alice, MessageType.LOBBY_UPDATE)
                assert [p["username"] for p in join_broadcast.payload["players"]] == [
                    "Alice",
                    "DropBob",
                ]
            finally:
                raw_sock.close()

            drop_broadcast = _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            assert drop_broadcast.payload["players"] == [
                {"player_id": alice.player_id, "username": "Alice", "is_host": True}
            ]
            assert lobby.player_count == 1


def test_full_game_routing_start_play_errors_and_game_over_over_tcp() -> None:
    observed_states: list[GameStateProtocol] = []
    observed_game_overs: list[EngineResult] = []
    disconnected_midgame: list[str] = []

    def _on_state(st: GameStateProtocol) -> None:
        observed_states.append(st)
        server.broadcast_raw(
            MessageType.STATE_UPDATE,
            {
                "phase": st.phase.value,
                "active_player_id": st.active_player_id,
                "top_card": st.table.top_card.card_id if st.table.top_card else None,
            },
            joined_only=True,
        )

    def _on_game_over(res: EngineResult) -> None:
        observed_game_overs.append(res)
        server.broadcast_raw(
            MessageType.GAME_OVER,
            {
                "phase": res.state.phase.value,
                "reason": res.reason,
                "winner_id": res.winner_id,
                "winner_username": "Charlie",
            },
            joined_only=True,
        )

    server, lobby, engine, router = _create_epic16_stack(
        min_players=3,
        max_players=4,
        initial_hand_size=2,
        hands={
            "player-1": ["a1", "a2"],
            "player-2": ["b1", "b2"],
            "player-3": ["c1"],
        },
        state_notifier=_on_state,
        game_over_notifier=_on_game_over,
        disconnect_handler=lambda conn: disconnected_midgame.append(conn.conn_id),
    )

    with server:
        with CardyClient() as alice, CardyClient() as bob, CardyClient() as charlie:
            alice.connect("127.0.0.1", server.port, "Alice")
            bob.connect("127.0.0.1", server.port, "Bob")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)

            # Host cannot start with 2 players when min_players=3
            alice.send_start_game()
            err_min = _recv_until_type(alice, MessageType.ERROR)
            assert err_min.payload["code"] == "NOT_ENOUGH_PLAYERS"

            charlie.connect("127.0.0.1", server.port, "Charlie")
            _recv_until_type(alice, MessageType.LOBBY_UPDATE)
            _recv_until_type(bob, MessageType.LOBBY_UPDATE)
            _recv_until_type(charlie, MessageType.LOBBY_UPDATE)

            # Guest rejected when calling START_GAME
            bob.send_start_game()
            err_host = _recv_until_type(bob, MessageType.ERROR)
            assert err_host.payload["code"] == "NOT_HOST"

            # Host starts game
            alice.send_start_game()
            for client in (alice, bob, charlie):
                st_msg = _recv_until_type(client, MessageType.STATE_UPDATE)
                assert st_msg.payload == {
                    "phase": "PLAYING",
                    "active_player_id": "player-1",
                    "top_card": None,
                }
            assert lobby.phase is GamePhase.PLAYING
            assert len(observed_states) == 1

            # Unjoined mid-game TCP probe disconnecting does NOT trigger disconnect_handler
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.settimeout(3.0)
            probe.connect(("127.0.0.1", server.port))
            try:
                assert _wait_until(lambda: server.connection_count == 4)
                probe_reader = FrameReader()
                send_message(probe, make_message(MessageType.JOIN, {"username": "Latecomer"}))
                late_err = probe_reader.recv_message(probe)
                assert late_err is not None and late_err["type"] == "ERROR"
                assert late_err["payload"]["code"] == "GAME_ALREADY_STARTED"
            finally:
                probe.close()
            assert _wait_until(lambda: server.connection_count == 3)
            assert disconnected_midgame == []

            # Out-of-turn play rejected
            bob.send_action("play", {"card_ids": ["b1"]})
            err_turn = _recv_until_type(bob, MessageType.ERROR)
            assert err_turn.payload["code"] == "OUT_OF_TURN"

            # Invalid card rejected for active player
            alice.send_action("play", {"card_ids": ["missing-card"]})
            err_card = _recv_until_type(alice, MessageType.ERROR)
            assert err_card.payload["code"] == "INVALID_CARD"

            # Valid plays advance turn rotation through FakeGameEngine
            alice.send_action("play", {"card_ids": ["a1"]})
            for client in (alice, bob, charlie):
                st_msg = _recv_until_type(client, MessageType.STATE_UPDATE)
                assert st_msg.payload == {
                    "phase": "PLAYING",
                    "active_player_id": "player-2",
                    "top_card": "a1",
                }

            bob.send_action("play", {"card_ids": ["b1"]})
            for client in (alice, bob, charlie):
                st_msg = _recv_until_type(client, MessageType.STATE_UPDATE)
                assert st_msg.payload == {
                    "phase": "PLAYING",
                    "active_player_id": "player-3",
                    "top_card": "b1",
                }

            # Charlie plays last card -> GAME_OVER broadcast to all clients
            charlie.send_action("play", {"card_ids": ["c1"]})
            for client in (alice, bob, charlie):
                go_msg = _recv_until_type(client, MessageType.GAME_OVER)
                assert go_msg.payload == {
                    "phase": "FINISHED",
                    "reason": "empty_hand",
                    "winner_id": "player-3",
                    "winner_username": "Charlie",
                }

            assert lobby.phase is GamePhase.FINISHED
            assert engine.get_state().phase is GamePhase.FINISHED
            assert len(observed_game_overs) == 1
            assert observed_game_overs[0].winner_id == "player-3"

            # Further ACTION after GAME_OVER is rejected
            alice.send_action("play", {"card_ids": ["a2"]})
            err_post = _recv_until_type(alice, MessageType.ERROR)
            assert err_post.payload["code"] == "INVALID_ACTION"
            assert router.is_attached is True

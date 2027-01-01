"""Unit tests for server-side lobby management (Issue #19)."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import EngineError
from cardy.networking.lobby import LobbyError, LobbyManager, LobbyPlayer


def make_config(min_players: int = 2, max_players: int = 4) -> GameConfig:
    return GameConfig(
        deck_size=52,
        initial_hand_size=5,
        min_players=min_players,
        max_players=max_players,
        game_name="cardy-lobby-test",
    )


# ---------------------------------------------------------------------------
# Initialization & Error Type
# ---------------------------------------------------------------------------


def test_lobby_manager_init_validation() -> None:
    with pytest.raises(TypeError):
        LobbyManager(config={"min_players": 2})  # type: ignore[arg-type]

    cfg = make_config()
    with pytest.raises(ValueError):
        LobbyManager(cfg, host_token="")
    with pytest.raises(ValueError):
        LobbyManager(cfg, host_token=123)  # type: ignore[arg-type]

    lobby = LobbyManager(cfg)
    assert lobby.config == cfg
    assert lobby.phase is GamePhase.LOBBY
    assert lobby.started is False
    assert lobby.host_id is None
    assert lobby.player_count == 0
    assert lobby.list_players() == []


def test_lobby_error_inherits_engine_error_and_exposes_code_and_message() -> None:
    err = LobbyError("Only host can start", code="NOT_HOST")
    assert isinstance(err, EngineError)
    assert err.code == "NOT_HOST"
    assert err.message == "Only host can start"
    assert str(err) == "Only host can start"

    default_err = LobbyError("Generic failure")
    assert default_err.code == "LOBBY_ERROR"
    assert default_err.message == "Generic failure"


# ---------------------------------------------------------------------------
# Registration, Validation & Capacity
# ---------------------------------------------------------------------------


def test_register_players_assigns_ids_strips_username_and_preserves_join_order() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))

    p1 = lobby.register_player("conn-1", "  Alice  ")
    p2 = lobby.register_player("conn-2", "Bob")
    p3 = lobby.register_player("conn-3", "Charlie")

    assert p1 == LobbyPlayer(player_id="player-1", username="Alice", conn_id="conn-1", is_host=True)
    assert p2 == LobbyPlayer(player_id="player-2", username="Bob", conn_id="conn-2", is_host=False)
    assert p3 == LobbyPlayer(player_id="player-3", username="Charlie", conn_id="conn-3", is_host=False)

    assert lobby.player_count == 3
    assert lobby.list_players() == [p1, p2, p3]
    assert lobby.get_player("player-2") == p2
    assert lobby.get_by_conn("conn-3") == p3
    assert lobby.get_player("player-999") is None
    assert lobby.get_by_conn("conn-999") is None
    assert lobby.host_id == "player-1"
    assert lobby.is_host("player-1") is True
    assert lobby.is_host("player-2") is False
    assert lobby.is_host("unknown") is False


@pytest.mark.parametrize("bad_username", ["", "   ", "\t\n", None, 42])
def test_register_player_rejects_invalid_username(bad_username: Any) -> None:
    lobby = LobbyManager(make_config())
    with pytest.raises(LobbyError) as exc_info:
        lobby.register_player("conn-1", bad_username)
    assert exc_info.value.code == "INVALID_USERNAME"


@pytest.mark.parametrize("bad_conn", ["", "   ", None, 123])
def test_register_player_rejects_invalid_conn_id(bad_conn: Any) -> None:
    lobby = LobbyManager(make_config())
    with pytest.raises(LobbyError) as exc_info:
        lobby.register_player(bad_conn, "Alice")
    assert exc_info.value.code == "INVALID_CONNECTION"


def test_register_player_rejects_duplicate_conn_and_duplicate_username() -> None:
    lobby = LobbyManager(make_config())
    lobby.register_player("conn-1", "Alice")

    with pytest.raises(LobbyError) as dup_conn:
        lobby.register_player("conn-1", "Bob")
    assert dup_conn.value.code == "ALREADY_JOINED"

    with pytest.raises(LobbyError) as dup_user:
        lobby.register_player("conn-2", "  Alice ")
    assert dup_user.value.code == "DUPLICATE_USERNAME"


def test_register_player_rejects_when_lobby_full() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=2))
    lobby.register_player("conn-1", "Alice")
    lobby.register_player("conn-2", "Bob")

    with pytest.raises(LobbyError) as exc_info:
        lobby.register_player("conn-3", "Charlie")
    assert exc_info.value.code == "LOBBY_FULL"
    assert lobby.player_count == 2


def test_register_player_rejects_after_game_started() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    lobby.register_player("conn-1", "Alice")
    lobby.register_player("conn-2", "Bob")
    lobby.mark_started()

    with pytest.raises(LobbyError) as exc_info:
        lobby.register_player("conn-3", "Charlie")
    assert exc_info.value.code == "GAME_ALREADY_STARTED"

    lobby.set_phase(GamePhase.FINISHED)
    with pytest.raises(LobbyError) as exc_finished:
        lobby.register_player("conn-4", "Dana")
    assert exc_finished.value.code == "GAME_ALREADY_STARTED"


# ---------------------------------------------------------------------------
# Host Token Enforcement
# ---------------------------------------------------------------------------


def test_host_assignment_with_host_token() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4), host_token="secret-42")

    # Guest joining first without token does NOT become host
    guest = lobby.register_player("conn-1", "Guest")
    assert guest.is_host is False
    assert lobby.host_id is None

    # Wrong token or non-string token rejected
    with pytest.raises(LobbyError) as bad_tok:
        lobby.register_player("conn-2", "BadHost", host_token="wrong")
    assert bad_tok.value.code == "INVALID_HOST_TOKEN"

    with pytest.raises(LobbyError) as non_str_tok:
        lobby.register_player("conn-2", "BadHost", host_token=999)  # type: ignore[arg-type]
    assert non_str_tok.value.code == "INVALID_HOST_TOKEN"

    # Valid token claims host
    host = lobby.register_player("conn-3", "RealHost", host_token="secret-42")
    assert host.is_host is True
    assert lobby.host_id == host.player_id
    assert lobby.is_host(host.player_id) is True

    # Second claim with same valid token rejected
    with pytest.raises(LobbyError) as dup_host:
        lobby.register_player("conn-4", "SecondHost", host_token="secret-42")
    assert dup_host.value.code == "HOST_ALREADY_EXISTS"


# ---------------------------------------------------------------------------
# Player Removal & Host Reassignment
# ---------------------------------------------------------------------------


def test_remove_player_and_host_promotion_without_host_token() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    p1 = lobby.register_player("conn-1", "Alice")
    p2 = lobby.register_player("conn-2", "Bob")
    p3 = lobby.register_player("conn-3", "Charlie")

    assert lobby.remove_player("missing") is None
    assert lobby.remove_by_conn("missing") is None

    # Removing host in LOBBY promotes next player in join order (Bob)
    removed_host = lobby.remove_player(p1.player_id)
    assert removed_host == p1
    assert lobby.get_player(p1.player_id) is None
    assert lobby.get_by_conn("conn-1") is None
    assert lobby.host_id == p2.player_id
    assert lobby.is_host(p2.player_id) is True

    remaining = lobby.list_players()
    assert [(p.player_id, p.username, p.is_host) for p in remaining] == [
        ("player-2", "Bob", True),
        ("player-3", "Charlie", False),
    ]
    assert lobby.get_by_conn("conn-2") == LobbyPlayer("player-2", "Bob", "conn-2", True)

    # Removing non-host by conn preserves host
    removed_charlie = lobby.remove_by_conn("conn-3")
    assert removed_charlie == p3
    assert lobby.host_id == "player-2"

    # Username and conn_id freed for re-registration with a new player_id
    rejoined = lobby.register_player("conn-1", "Alice")
    assert rejoined.player_id == "player-4"
    assert rejoined.is_host is False

    # Remove all players -> host_id becomes None, next joiner becomes host
    lobby.remove_by_conn("conn-2")
    lobby.remove_by_conn("conn-1")
    assert lobby.host_id is None
    assert lobby.list_players() == []

    new_first = lobby.register_player("conn-5", "Eve")
    assert new_first.is_host is True
    assert lobby.host_id == new_first.player_id


def test_remove_host_with_host_token_does_not_promote_guest() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4), host_token="tok")
    guest = lobby.register_player("conn-1", "Guest")
    host = lobby.register_player("conn-2", "Host", host_token="tok")

    lobby.remove_player(host.player_id)
    assert lobby.host_id is None
    assert lobby.is_host(guest.player_id) is False

    # Host can reconnect with token and reclaim host
    reclaimed = lobby.register_player("conn-3", "HostReturn", host_token="tok")
    assert reclaimed.is_host is True
    assert lobby.host_id == reclaimed.player_id


def test_remove_host_during_playing_does_not_reassign_lobby_host() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    p1 = lobby.register_player("conn-1", "Alice")
    p2 = lobby.register_player("conn-2", "Bob")
    lobby.mark_started()

    lobby.remove_player(p1.player_id)
    assert lobby.is_host(p2.player_id) is False
    assert lobby.host_id is None


# ---------------------------------------------------------------------------
# START_GAME Validation, Phase Transitions & Reset
# ---------------------------------------------------------------------------


def test_validate_start_game_enforces_host_min_players_and_phase() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    p1 = lobby.register_player("conn-1", "Alice")

    # Unknown player
    with pytest.raises(LobbyError) as unknown:
        lobby.validate_start_game("player-99")
    assert unknown.value.code == "PLAYER_NOT_FOUND"

    # Too few players (host alone with min_players=2)
    with pytest.raises(LobbyError) as not_enough:
        lobby.validate_start_game(p1.player_id)
    assert not_enough.value.code == "NOT_ENOUGH_PLAYERS"

    # Second player joins -> non-host still blocked
    p2 = lobby.register_player("conn-2", "Bob")
    with pytest.raises(LobbyError) as not_host:
        lobby.validate_start_game(p2.player_id)
    assert not_host.value.code == "NOT_HOST"

    # Host succeeds and gets ordered (player_id, username) tuples
    ordered = lobby.validate_start_game(p1.player_id)
    assert ordered == [("player-1", "Alice"), ("player-2", "Bob")]
    # validate_start_game does not mutate started until mark_started() is called
    assert lobby.started is False

    lobby.mark_started()
    assert lobby.started is True
    assert lobby.phase is GamePhase.PLAYING

    # Cannot validate or mark_started again once started
    with pytest.raises(LobbyError) as already_started:
        lobby.validate_start_game(p1.player_id)
    assert already_started.value.code == "GAME_ALREADY_STARTED"

    with pytest.raises(LobbyError) as mark_again:
        lobby.mark_started()
    assert mark_again.value.code == "GAME_ALREADY_STARTED"


def test_set_phase_and_reset() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    lobby.register_player("conn-1", "Alice")
    lobby.register_player("conn-2", "Bob")
    lobby.mark_started()

    with pytest.raises(ValueError):
        lobby.set_phase("PLAYING")  # type: ignore[arg-type]

    lobby.set_phase(GamePhase.FINISHED)
    assert lobby.phase is GamePhase.FINISHED
    assert lobby.started is True

    # Reset keeping players
    lobby.reset(keep_players=True)
    assert lobby.phase is GamePhase.LOBBY
    assert lobby.started is False
    assert len(lobby.list_players()) == 2
    assert lobby.host_id == "player-1"

    # Full reset clears players
    lobby.mark_started()
    lobby.reset()
    assert lobby.phase is GamePhase.LOBBY
    assert lobby.started is False
    assert lobby.list_players() == []
    assert lobby.host_id is None


# ---------------------------------------------------------------------------
# LOBBY_UPDATE Payload & Thread Safety
# ---------------------------------------------------------------------------


def test_to_lobby_payload_matches_project_schema() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    assert lobby.to_lobby_payload() == {
        "phase": "LOBBY",
        "host_id": None,
        "players": [],
        "min_players": 2,
        "max_players": 4,
        "game_name": "cardy-lobby-test",
    }

    p1 = lobby.register_player("conn-1", "Alice")
    p2 = lobby.register_player("conn-2", "Bob")

    assert lobby.to_lobby_payload() == {
        "phase": "LOBBY",
        "host_id": p1.player_id,
        "players": [
            {"player_id": "player-1", "username": "Alice", "is_host": True},
            {"player_id": "player-2", "username": "Bob", "is_host": False},
        ],
        "min_players": 2,
        "max_players": 4,
        "game_name": "cardy-lobby-test",
    }

    lobby.remove_player(p1.player_id)
    assert lobby.to_lobby_payload() == {
        "phase": "LOBBY",
        "host_id": p2.player_id,
        "players": [
            {"player_id": "player-2", "username": "Bob", "is_host": True},
        ],
        "min_players": 2,
        "max_players": 4,
        "game_name": "cardy-lobby-test",
    }


def test_concurrent_register_player_is_thread_safe_and_enforces_capacity() -> None:
    lobby = LobbyManager(make_config(min_players=2, max_players=4))
    num_threads = 10
    barrier = threading.Barrier(num_threads)
    joined: list[LobbyPlayer] = []
    rejected: list[str] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        barrier.wait(timeout=3.0)
        try:
            player = lobby.register_player(f"conn-{idx}", f"User-{idx}")
            with lock:
                joined.append(player)
        except LobbyError as exc:
            with lock:
                rejected.append(exc.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert len(joined) == 4
    assert rejected == ["LOBBY_FULL"] * 6
    assert sum(1 for p in joined if p.is_host) == 1
    assert len({p.player_id for p in joined}) == 4
    assert lobby.player_count == 4

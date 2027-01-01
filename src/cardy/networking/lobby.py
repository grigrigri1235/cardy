"""Server-side lobby management for cardy (Issue #19)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from cardy.contracts.config import GameConfig
from cardy.contracts.engine import GamePhase
from cardy.contracts.errors import EngineError


class LobbyError(EngineError):
    """Exception raised for lobby registration or game-start validation errors."""

    code: str = "LOBBY_ERROR"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message, code=code)
        self.message: str = message


@dataclass(frozen=True, slots=True)
class LobbyPlayer:
    """Immutable snapshot of a player registered in the lobby."""

    player_id: str
    username: str
    conn_id: str
    is_host: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable lobby player entry for ``LOBBY_UPDATE``."""
        return {
            "player_id": self.player_id,
            "username": self.username,
            "is_host": self.is_host,
        }


class LobbyManager:
    """Thread-safe lobby registry, host tracker, and start-game validator.

    Maintains connected players in join order, assigns unique ``player_id``
    values, enforces ``GameConfig`` player bounds, and restricts ``START_GAME``
    to the lobby host.
    """

    def __init__(
        self,
        config: GameConfig,
        host_token: str | None = None,
    ) -> None:
        if not isinstance(config, GameConfig):
            raise TypeError(
                f"config must be a GameConfig instance, got {type(config).__name__}."
            )
        if host_token is not None and (
            not isinstance(host_token, str) or not host_token
        ):
            raise ValueError("host_token must be a non-empty string or None.")

        self._config = config
        self._host_token = host_token
        self._lock = threading.RLock()
        self._phase: GamePhase = GamePhase.LOBBY
        self._players: list[LobbyPlayer] = []
        self._by_id: dict[str, LobbyPlayer] = {}
        self._by_conn: dict[str, LobbyPlayer] = {}
        self._player_seq = 0

    @property
    def config(self) -> GameConfig:
        """Return the immutable ``GameConfig`` governing this lobby."""
        return self._config

    @property
    def phase(self) -> GamePhase:
        """Return the current ``GamePhase`` tracked by the lobby."""
        with self._lock:
            return self._phase

    @property
    def started(self) -> bool:
        """Return ``True`` once the session has left the ``LOBBY`` phase."""
        with self._lock:
            return self._phase != GamePhase.LOBBY

    @property
    def host_id(self) -> str | None:
        """Return the current host's ``player_id``, or ``None`` if unassigned."""
        with self._lock:
            for player in self._players:
                if player.is_host:
                    return player.player_id
            return None

    @property
    def player_count(self) -> int:
        """Return the number of players currently in the lobby."""
        with self._lock:
            return len(self._players)

    def is_host(self, player_id: str) -> bool:
        """Return ``True`` if ``player_id`` is registered and marked as host."""
        with self._lock:
            player = self._by_id.get(player_id)
            return player.is_host if player is not None else False

    def list_players(self) -> list[LobbyPlayer]:
        """Return a thread-safe list of lobby players in join order."""
        with self._lock:
            return list(self._players)

    def get_player(self, player_id: str) -> LobbyPlayer | None:
        """Look up a registered player by ``player_id``."""
        with self._lock:
            return self._by_id.get(player_id)

    def get_by_conn(self, conn_id: str) -> LobbyPlayer | None:
        """Look up a registered player by connection ``conn_id``."""
        with self._lock:
            return self._by_conn.get(conn_id)

    def register_player(
        self,
        conn_id: str,
        username: str,
        host_token: str | None = None,
    ) -> LobbyPlayer:
        """Validate and register an incoming player into the lobby.

        Assigns a unique ``player_id`` (``player-1``, ``player-2``, ...) and
        determines ``is_host`` via ``host_token`` when configured, or else
        promotes the first player to join when no host exists.
        """
        with self._lock:
            if self._phase != GamePhase.LOBBY:
                raise LobbyError(
                    "Cannot join lobby: game has already started.",
                    code="GAME_ALREADY_STARTED",
                )

            if not isinstance(conn_id, str) or not conn_id.strip():
                raise LobbyError(
                    "Connection ID must be a non-empty string.",
                    code="INVALID_CONNECTION",
                )

            if conn_id in self._by_conn:
                raise LobbyError(
                    f"Connection '{conn_id}' is already registered in the lobby.",
                    code="ALREADY_JOINED",
                )

            if not isinstance(username, str) or not username.strip():
                raise LobbyError(
                    "Username must be a non-empty string.",
                    code="INVALID_USERNAME",
                )
            cleaned_username = username.strip()

            if any(p.username == cleaned_username for p in self._players):
                raise LobbyError(
                    f"Username '{cleaned_username}' is already taken.",
                    code="DUPLICATE_USERNAME",
                )

            if len(self._players) >= self._config.max_players:
                raise LobbyError(
                    f"Lobby is full (maximum {self._config.max_players} players).",
                    code="LOBBY_FULL",
                )

            if host_token is not None and not isinstance(host_token, str):
                raise LobbyError(
                    "Host token must be a string or null.",
                    code="INVALID_HOST_TOKEN",
                )

            host_exists = any(p.is_host for p in self._players)
            if self._host_token is not None:
                if host_token is None:
                    is_host = False
                elif host_token == self._host_token:
                    if host_exists:
                        raise LobbyError(
                            "A host player is already connected.",
                            code="HOST_ALREADY_EXISTS",
                        )
                    is_host = True
                else:
                    raise LobbyError(
                        "Provided host_token is invalid.",
                        code="INVALID_HOST_TOKEN",
                    )
            else:
                is_host = not host_exists

            self._player_seq += 1
            player_id = f"player-{self._player_seq}"
            player = LobbyPlayer(
                player_id=player_id,
                username=cleaned_username,
                conn_id=conn_id,
                is_host=is_host,
            )
            self._players.append(player)
            self._by_id[player_id] = player
            self._by_conn[conn_id] = player
            return player

    def remove_player(self, player_id: str) -> LobbyPlayer | None:
        """Remove a player by ``player_id``, preserving join order.

        If the host leaves while still in ``LOBBY`` and no ``host_token`` is
        configured, the next remaining player in join order is automatically
        promoted to host. When ``host_token`` is configured, ``host_id``
        becomes ``None`` so only a client presenting the token may claim host.
        """
        with self._lock:
            removed = self._by_id.pop(player_id, None)
            if removed is None:
                return None

            self._by_conn.pop(removed.conn_id, None)
            self._players = [p for p in self._players if p.player_id != player_id]

            if (
                removed.is_host
                and self._phase == GamePhase.LOBBY
                and self._host_token is None
                and self._players
            ):
                next_host = self._players[0]
                promoted = LobbyPlayer(
                    player_id=next_host.player_id,
                    username=next_host.username,
                    conn_id=next_host.conn_id,
                    is_host=True,
                )
                self._players[0] = promoted
                self._by_id[promoted.player_id] = promoted
                self._by_conn[promoted.conn_id] = promoted

            return removed

    def remove_by_conn(self, conn_id: str) -> LobbyPlayer | None:
        """Remove a player by connection ``conn_id`` if registered."""
        with self._lock:
            player = self._by_conn.get(conn_id)
            if player is None:
                return None
            return self.remove_player(player.player_id)

    def validate_start_game(self, player_id: str) -> list[tuple[str, str]]:
        """Validate ``START_GAME`` eligibility and return ordered player tuples.

        Enforces that ``player_id`` belongs to the lobby, the game has not
        already started, the requester is the host (``NOT_HOST``), and at
        least ``config.min_players`` players are present (``NOT_ENOUGH_PLAYERS``).
        Returns ``[(player_id, username), ...]`` in join order for
        ``GameEngineProtocol.start_game``.
        """
        with self._lock:
            player = self._by_id.get(player_id)
            if player is None:
                raise LobbyError(
                    f"Player '{player_id}' is not registered in the lobby.",
                    code="PLAYER_NOT_FOUND",
                )

            if self._phase != GamePhase.LOBBY:
                raise LobbyError(
                    "Game has already started.",
                    code="GAME_ALREADY_STARTED",
                )

            if not player.is_host:
                raise LobbyError(
                    "Only the host can start the game.",
                    code="NOT_HOST",
                )

            if len(self._players) < self._config.min_players:
                raise LobbyError(
                    f"At least {self._config.min_players} players are required to start "
                    f"(currently {len(self._players)}).",
                    code="NOT_ENOUGH_PLAYERS",
                )

            if len(self._players) > self._config.max_players:
                raise LobbyError(
                    f"Player count ({len(self._players)}) exceeds max_players "
                    f"({self._config.max_players}).",
                    code="LOBBY_FULL",
                )

            return [(p.player_id, p.username) for p in self._players]

    def mark_started(self) -> None:
        """Transition the lobby phase from ``LOBBY`` to ``PLAYING``."""
        with self._lock:
            if self._phase != GamePhase.LOBBY:
                raise LobbyError(
                    "Game has already started.",
                    code="GAME_ALREADY_STARTED",
                )
            self._phase = GamePhase.PLAYING

    def set_phase(self, phase: GamePhase) -> None:
        """Explicitly update the tracked ``GamePhase``."""
        if not isinstance(phase, GamePhase):
            raise ValueError(
                f"phase must be a GamePhase, got {type(phase).__name__}."
            )
        with self._lock:
            self._phase = phase

    def reset(self, *, keep_players: bool = False) -> None:
        """Reset lobby state back to ``GamePhase.LOBBY``."""
        with self._lock:
            self._phase = GamePhase.LOBBY
            if not keep_players:
                self._players.clear()
                self._by_id.clear()
                self._by_conn.clear()
            elif (
                self._host_token is None
                and self._players
                and not any(p.is_host for p in self._players)
            ):
                first = self._players[0]
                promoted = LobbyPlayer(
                    player_id=first.player_id,
                    username=first.username,
                    conn_id=first.conn_id,
                    is_host=True,
                )
                self._players[0] = promoted
                self._by_id[promoted.player_id] = promoted
                self._by_conn[promoted.conn_id] = promoted

    def to_lobby_payload(self) -> dict[str, Any]:
        """Build a ``LOBBY_UPDATE`` wire payload matching ``PROJECT.md``."""
        with self._lock:
            return {
                "phase": self._phase.value,
                "host_id": self.host_id,
                "players": [player.to_dict() for player in self._players],
                "min_players": self._config.min_players,
                "max_players": self._config.max_players,
                "game_name": self._config.game_name,
            }


__all__ = [
    "LobbyError",
    "LobbyManager",
    "LobbyPlayer",
]

"""Shared pytest fixtures for cardy tests."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cardy.contracts.config import GameConfig
from tests.doubles.fake_engine import FakeGameEngine


@pytest.fixture
def valid_config_dict() -> dict[str, Any]:
    return {
        "deck_size": 52,
        "initial_hand_size": 5,
        "min_players": 2,
        "max_players": 4,
        "game_name": "cardy-test",
    }


@pytest.fixture
def sample_config(valid_config_dict: dict[str, Any]) -> GameConfig:
    return GameConfig.from_dict(valid_config_dict)


@pytest.fixture
def sample_config_file(tmp_path: Path, valid_config_dict: dict[str, Any]) -> Path:
    cfg_path = tmp_path / "game_config.json"
    cfg_path.write_text(json.dumps(valid_config_dict), encoding="utf-8")
    return cfg_path


@pytest.fixture
def fake_engine(sample_config: GameConfig) -> FakeGameEngine:
    return FakeGameEngine(config=sample_config)


@pytest.fixture
def tcp_socket_pair() -> Iterator[tuple[socket.socket, socket.socket]]:
    """Create a real connected loopback TCP socket pair (Windows-compatible)."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    host, port = listener.getsockname()

    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.settimeout(5.0)
    client.connect((host, port))
    server, _ = listener.accept()
    server.settimeout(5.0)
    listener.close()

    try:
        yield client, server
    finally:
        client.close()
        server.close()

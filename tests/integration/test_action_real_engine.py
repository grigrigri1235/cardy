"""ACTION messages (play / pass) against the real engine adapter (#90).

Two clients over real localhost TCP, ``make_engine`` as the engine factory.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cardy.engine.adapter import make_engine
from cardy.networking import CardyClient
from cardy.networking.shutdown import ShutdownMode
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.start_screen import StartScreenResult, host_game, join_game
from tests.doubles.fake_engine import wire_card

_TIMEOUT = 5.0
_CONFIG = {
    "game_name": "action-real-engine",
    "deck_size": 12,
    "initial_hand_size": 2,
    "min_players": 2,
    "max_players": 4,
}


def _next(client: CardyClient, *wanted: MessageType) -> WireMessage:
    deadline = time.monotonic() + _TIMEOUT
    while time.monotonic() < deadline:
        msg = client.receive(timeout=max(0.05, deadline - time.monotonic()))
        if msg is None:
            continue
        if msg.type in wanted:
            return msg
        if msg.type is MessageType.ERROR:
            raise AssertionError(f"Unexpected ERROR for {client.username!r}: {msg.payload}")
    raise AssertionError(f"Timed out waiting for {wanted} on {client.username!r}.")


def _hand(state: dict[str, Any]) -> list[str]:
    return [c["card_id"] for c in state["you"]["hand"]]


@pytest.fixture
def game(tmp_path: Path) -> Iterator[tuple[CardyClient, CardyClient, dict[Any, dict[str, Any]]]]:
    config = tmp_path / "config.json"
    config.write_text(json.dumps(_CONFIG), encoding="utf-8")
    host: StartScreenResult = host_game(
        config,
        "Hana",
        engine_factory=make_engine,
        shutdown_mode=ShutdownMode.KEEP_OPEN,
        socket_timeout=0.05,
    )
    hana = host.client
    omar = join_game(host.host, host.port, "Omar").client
    try:
        for c in (hana, omar):
            while len(_next(c, MessageType.LOBBY_UPDATE).payload["players"]) != 2:
                pass
        hana.send_start_game()
        states = {c: _next(c, MessageType.STATE_UPDATE).payload for c in (hana, omar)}
        yield hana, omar, states
    finally:
        hana.close()
        omar.close()
        if host.server is not None:
            host.server.stop()


def test_action_play_and_pass_on_real_engine(
    game: tuple[CardyClient, CardyClient, dict[Any, dict[str, Any]]],
) -> None:
    hana, omar, states = game
    by_id = {hana.player_id: hana, omar.player_id: omar}
    active = by_id[states[hana]["active_player_id"]]
    other = omar if active is hana else hana

    # Pass is not supported by the real engine: unicast ERROR, nothing for the other client.
    active.send_action("pass")
    err = _next(active, MessageType.ERROR)
    assert err.payload["code"] == "INVALID_ACTION"
    assert other.receive(timeout=0.3) is None

    # Server is alive: a legal ACTION play reaches both clients as STATE_UPDATE.
    card = _hand(states[active])[0]
    active.send_action("play", {"card_ids": [card]})
    new_states = {c: _next(c, MessageType.STATE_UPDATE).payload for c in (hana, omar)}
    for state in new_states.values():
        assert state["table"]["top_card"] == wire_card(card)
        assert state["active_player_id"] == other.player_id
    assert card not in _hand(new_states[active])

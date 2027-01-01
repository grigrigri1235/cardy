"""Acceptance tests: the host of a web game leaves in mid-game (#139).

Every player has their own web session. They play over real loopback TCP, with the
real engine and ``configs/president.json``. A browser is a queue of one session.
"""

from __future__ import annotations

import asyncio
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from cardy.engine.adapter import make_engine
from cardy.ui.web.session import WebSessionBridge

CONFIG = Path(__file__).resolve().parents[2] / "configs" / "president.json"
WAIT = 10.0
TRIES = 15


class Browser:
    """One browser of a session. It logs every message and never waits forever."""

    def __init__(self, bridge):
        self.queue = asyncio.Queue()
        self.log = []
        bridge.subscribe(asyncio.get_running_loop(), self.queue)

    async def until(self, kind, match=lambda payload: True):
        try:
            async with asyncio.timeout(WAIT):
                while True:
                    message = await self.queue.get()
                    self.log.append(message)
                    assert message["type"] != "ERROR", message["payload"]
                    if message["type"] == kind and match(message["payload"]):
                        return message["payload"]
        except TimeoutError:
            raise AssertionError(
                f"expected {kind}, the browser got only {self.types()}"
            ) from None

    def types(self):
        return [message["type"] for message in self.log]


@asynccontextmanager
async def game_in_progress(*names):
    """Host, join, start and play one card. Yield sessions, browsers and port.

    The first name is the host. Every session is closed at the end.
    """
    bridges = [WebSessionBridge(engine_factory=make_engine) for _ in names]
    try:
        host = bridges[0]
        port = (await asyncio.to_thread(host.host, CONFIG, names[0]))["port"]
        browsers = [Browser(host)]
        for bridge, name in zip(bridges[1:], names[1:]):
            await asyncio.to_thread(bridge.join, "127.0.0.1", port, name)
            browsers.append(Browser(bridge))
        await browsers[0].until(
            "LOBBY_UPDATE", lambda lobby: len(lobby["players"]) == len(names)
        )
        assert host.send({"type": "START_GAME"}) is None

        states = [await browser.until("STATE_UPDATE") for browser in browsers]
        ids = [bridge.session_info()["player_id"] for bridge in bridges]
        turn = ids.index(states[0]["active_player_id"])
        card = states[turn]["you"]["hand"][0]["card_id"]
        play = {"action_type": "play", "payload": {"card_ids": [card]}}
        assert bridges[turn].send({"type": "ACTION", "payload": play}) is None
        for browser in browsers:
            await browser.until("STATE_UPDATE")  # the card that was played
        yield bridges, browsers, port
    finally:
        for bridge in bridges:
            await asyncio.to_thread(bridge.disconnect)


async def leave(host):
    """The host's browser leaves the game."""
    assert await asyncio.to_thread(host.send, {"type": "LEAVE"}) is None


async def one_two_player_try():
    """Return what the remaining player saw wrong, or ``None``."""
    async with game_in_progress("Ann", "Bob") as (bridges, browsers, _port):
        host, joiner = bridges
        browser = browsers[1]
        bob = joiner.session_info()["player_id"]
        seen = len(browser.log)
        await leave(host)
        lost = await browser.until("LOCAL_DISCONNECT")

        after = browser.log[seen:]
        ends = [m for m in after if m["type"] in ("GAME_OVER", "LOCAL_DISCONNECT")]
        types = [m["type"] for m in ends]
        if types != ["GAME_OVER", "LOCAL_DISCONNECT"]:
            return f"got {types}, after_game_over={lost['after_game_over']}"
        winner = ends[0]["payload"]["winner_id"]
        if winner != bob:
            return f"GAME_OVER names {winner!r} as winner, not Bob ({bob!r})"
        if lost["after_game_over"] is not True:
            return f"after_game_over={lost['after_game_over']!r}"
        return None


def test_the_remaining_player_always_wins_before_the_disconnect_notice():
    async def scenario():
        return [await one_two_player_try() for _ in range(TRIES)]

    results = asyncio.run(scenario())
    wrong = [f"try {n}: {why}" for n, why in enumerate(results, 1) if why]
    assert not wrong, (
        f"{len(wrong)} of {TRIES} tries went wrong. Expected GAME_OVER naming Bob, "
        "then LOCAL_DISCONNECT with after_game_over true.\n" + "\n".join(wrong)
    )


def test_a_browser_connecting_after_the_host_left_gets_the_game_over():
    async def scenario():
        async with game_in_progress("Ann", "Bob") as (bridges, browsers, _port):
            host, joiner = bridges
            await leave(host)
            await browsers[1].until("LOCAL_DISCONNECT")

            late = Browser(joiner)
            await late.until("LOCAL_DISCONNECT")
            assert "GAME_OVER" in late.types(), (
                f"expected GAME_OVER in the snapshot, got {late.types()}"
            )
            over = next(m for m in late.log if m["type"] == "GAME_OVER")
            assert over["payload"]["winner_id"] == joiner.session_info()["player_id"]

    asyncio.run(scenario())


def test_with_three_players_the_server_ends_and_nobody_wins():
    async def scenario():
        async with game_in_progress("Ann", "Bob", "Cat") as (bridges, browsers, port):
            await leave(bridges[0])
            with pytest.raises(ConnectionRefusedError):
                socket.create_connection(("127.0.0.1", port), timeout=WAIT).close()

            for bridge, browser in zip(bridges[1:], browsers[1:]):
                lost = await browser.until("LOCAL_DISCONNECT")
                late = Browser(bridge)
                await late.until("LOCAL_DISCONNECT")
                for seen in (browser, late):
                    assert "GAME_OVER" not in seen.types(), (
                        f"expected no GAME_OVER, got {seen.types()}"
                    )
                assert lost["after_game_over"] is False

    asyncio.run(scenario())

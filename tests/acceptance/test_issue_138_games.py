"""Acceptance tests for #138: both shipped games play to the end in two scripted consoles."""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
from typing import Any

import pytest

from cardy.engine.adapter import make_engine
from cardy.networking.shutdown import ShutdownMode
from cardy.ui.app import run_app

REPO = Path(__file__).resolve().parents[2]


class Console:
    """A player who only reads the screen: tries each card, then passes if refused."""

    def __init__(self, opening: list[str]) -> None:
        self.opening = opening
        self.out: list[str] = []
        self.turn_screens: list[str] = []
        self.start_of_game: threading.Event | None = None
        self.turns = 0
        self.attempt = 0
        self.refusals = 0

    def say(self, text: str = "") -> None:
        self.out.append(str(text))

    def ask(self, prompt: str = "") -> str:
        if self.opening:
            return self.opening.pop(0)
        if prompt.startswith("Lobby command"):
            assert self.start_of_game is not None
            assert self.start_of_game.wait(timeout=5.0), "the second player never joined"
            return "start"
        self.turns += 1
        assert self.turns < 3000, "the game does not end"
        text = "\n".join(self.out)
        refusals = len(re.findall(r"(?m)^(?:\[ERROR:|Invalid|Failed to send)", text))
        self.attempt = self.attempt + 1 if refusals > self.refusals else 0
        self.refusals = refusals
        start = max(i for i, s in enumerate(self.out) if "Your Hand (" in s)
        screen = "\n".join(self.out[start:])  # actions may be printed after the table
        self.turn_screens.append(screen)
        hand = int(re.search(r"Your Hand \((\d+)\)", screen).group(1))
        listed = re.findall(r"(?m)^  (\S+) - ", screen)
        moves = [str(n) for n in range(1, hand + 1)] + (listed or ["pass"])
        assert self.attempt < len(moves), (
            f"the server refused every move on this screen:\n{screen}\n{self.out[-3:]}"
        )
        return moves[self.attempt]


def play(tmp_path: Path, config_name: str) -> tuple[Console, Console, dict[str, Any]]:
    data = json.loads((REPO / "configs" / config_name).read_text(encoding="utf-8"))
    data["shuffle_seed"] = 7
    config = tmp_path / config_name
    config.write_text(json.dumps(data), encoding="utf-8")

    port_ready, joined = threading.Event(), threading.Event()
    port: list[str] = []
    errors: list[BaseException] = []
    results: dict[str, Any] = {}

    class Host(Console):
        def say(self, text: str = "") -> None:
            super().say(text)
            found = re.search(r"join address:\s*[^:\s]+:(\d+)", str(text))
            if found:
                port.append(found.group(1))
            if port and "Alice (player-1) [HOST] (you)" in str(text):
                port_ready.set()

    class Joiner(Console):
        def say(self, text: str = "") -> None:
            super().say(text)
            if "Bob (player-2)" in str(text) and "Waiting for host to start..." in str(text):
                joined.set()

        def ask(self, prompt: str = "") -> str:
            if self.opening and self.opening[0] == "PORT":
                self.opening[0] = port[0]
            return super().ask(prompt)

    host = Host(["1", str(config), "Alice", "127.0.0.1", "0"])
    host.start_of_game = joined
    joiner = Joiner(["2", "127.0.0.1", "PORT", "Bob"])

    def run(name: str, console: Console, **extra: Any) -> None:
        try:
            if name == "join":
                assert port_ready.wait(timeout=5.0), "the host never listened"
            results[name] = run_app(
                socket_timeout=0.05,
                poll_timeout=0.05,
                receive_timeout=0.1,
                input_fn=console.ask,
                output_fn=console.say,
                **extra,
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(
            target=run,
            args=("host", host),
            kwargs={"engine_factory": make_engine, "shutdown_mode": ShutdownMode.CLOSE},
            daemon=True,
        ),
        threading.Thread(target=run, args=("join", joiner), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60.0)
    assert not any(t.is_alive() for t in threads), f"{config_name}: a console hangs"
    assert errors == [], f"{config_name}: {errors}"
    assert results["host"].game_over == results["join"].game_over
    return host, joiner, results["host"].game_over


@pytest.mark.parametrize("config_name", ["sample.json", "president.json"])
def test_game_plays_to_game_over_in_two_consoles(tmp_path: Path, config_name: str) -> None:
    host, joiner, game_over = play(tmp_path, config_name)
    assert game_over is not None and game_over["reason"] == "empty_hand", game_over
    assert host.turn_screens and joiner.turn_screens


@pytest.mark.parametrize("config_name", ["sample.json", "president.json"])
def test_game_screens_show_card_labels_and_server_actions(
    tmp_path: Path, config_name: str
) -> None:
    host, _, _ = play(tmp_path, config_name)
    first = host.turn_screens[0]
    assert re.search(r"(?m)^Actions:\n  \S+ - \S", first), (
        f"{config_name}: the turn screen should list the server's actions:\n{first}"
    )
    hand = re.findall(r"(?m)^  \d+\. (.+)$", first)
    # sample.json may hold blank cards, whose short label is the card id
    if config_name == "president.json":
        assert hand and not any(label.startswith("card-") for label in hand), (
            f"{config_name}: the hand should show short labels, not card ids:\n{first}"
        )

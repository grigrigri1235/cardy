"""Acceptance tests for the web server's answers (#139).

Each test runs the real program, ``python -m cardy --ui web --no-browser``, and
talks to it over real HTTP and WebSocket connections. A joiner is a second program.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("starlette")
pytest.importorskip("uvicorn")
httpx = pytest.importorskip("httpx")
websockets_client = pytest.importorskip("websockets.sync.client")

ROOT = Path(__file__).resolve().parents[2]
WAIT = 10.0

CONFIG_KEYS = (
    "game_name",
    "min_players",
    "max_players",
    "deck_size",
    "initial_hand_size",
)
HOST_KEYS = {
    "player_id",
    "username",
    "host",
    "port",
    "join_address",
    "is_host",
    "game_name",
}
IDLE = {**dict.fromkeys(HOST_KEYS), "connected": False, "is_host": False}

# One card each, so the first card played ends the game.
ONE_CARD_GAME = {
    "game_name": "one-card",
    "deck_size": 2,
    "initial_hand_size": 1,
    "min_players": 2,
    "max_players": 2,
    "deck": [{"face": "a"}, {"face": "b"}],
}


class Page:
    """One open page: a WebSocket that logs every message. Receives never hang."""

    def __init__(self, ws):
        self.ws = ws
        self.log = []

    def next(self):
        try:
            text = self.ws.recv(timeout=WAIT)
        except TimeoutError:
            seen = [m["type"] for m in self.log]
            raise AssertionError(f"expected another message, got only {seen}") from None
        message = json.loads(text)
        self.log.append(message)
        return message

    def until(self, kind, match=lambda payload: True):
        while True:
            message = self.next()
            if message["type"] == kind and match(message["payload"]):
                return message["payload"]
            assert message["type"] != "ERROR", (
                f"expected {kind}, got ERROR {message['payload']}"
            )

    def info(self):
        """The first message of a newly opened page."""
        message = self.next()
        assert message["type"] == "SESSION_INFO", f"expected SESSION_INFO, got {message}"
        return message["payload"]

    def send(self, kind, payload=None):
        self.ws.send(json.dumps({"type": kind, "payload": payload or {}}))


class Program:
    """A running ``cardy --ui web`` and the address it printed."""

    def __init__(self, cwd):
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-m", "cardy", "--ui", "web", "--no-browser"],
            cwd=cwd,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.client = None

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def wait_for_address(self):
        output = ""
        found = None
        while found is None:
            try:
                line = self.lines.get(timeout=WAIT)
            except queue.Empty:
                line = None
            assert line is not None, f"expected the web UI address, got: {output}"
            output += line
            found = re.search(r"http://127\.0\.0\.1:(\d+)/\?token=([\w-]+)", line)
        self.port, self.token = int(found[1]), found[2]
        self.base = f"http://127.0.0.1:{self.port}"
        self.client = httpx.Client(base_url=self.base, trust_env=False, timeout=WAIT)

    def stop(self):
        if self.client is not None:
            self.client.close()
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=WAIT)
        self.reader.join(timeout=WAIT)
        self.process.stdout.close()

    def get(self, path, token=True):
        headers = {"X-Cardy-Token": self.token} if token else {}
        return self.client.get(path, headers=headers)

    def post(self, path, body=None, token=True, origin=None):
        headers = {"Origin": origin or self.base}
        if token:
            headers["X-Cardy-Token"] = self.token
        return self.client.post(path, headers=headers, json=body)

    def host(self, config_path, username="Ann"):
        body = {"config_path": config_path, "username": username}
        return self.post("/api/host", body)

    def join(self, host_info, username="Bob"):
        body = {"host": host_info["host"], "port": host_info["port"], "username": username}
        return self.post("/api/join", body)

    @contextmanager
    def page(self):
        with websockets_client.connect(
            f"ws://127.0.0.1:{self.port}/ws?token={self.token}",
            origin=self.base,
            open_timeout=WAIT,
            close_timeout=WAIT,
        ) as ws:
            yield Page(ws)


@pytest.fixture
def folder(tmp_path):
    """A working folder with the shipped games, a one-card game and a file outside."""
    work = tmp_path / "work"
    shutil.copytree(ROOT / "configs", work / "configs")
    game = json.dumps(ONE_CARD_GAME)
    (work / "configs" / "one_card.json").write_text(game, encoding="utf-8")
    (work / "x.json").write_text(game, encoding="utf-8")
    return work


@pytest.fixture
def launch(folder):
    programs = []

    def start():
        program = Program(folder)
        programs.append(program)
        program.wait_for_address()
        return program

    yield start
    for program in programs:
        program.stop()


def ok(response):
    assert response.status_code == 200, f"expected 200, got {response.text}"
    return response.json()


def assert_error(response, status, code):
    assert response.status_code == status, f"expected {status} {code}: {response.text}"
    body = response.json()
    assert set(body) == {"code", "message"}, f"expected only code and message: {body}"
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]


def test_config_list_has_exactly_these_keys_for_each_game(launch, folder):
    data = ok(launch().get("/api/configs"))
    expected = []
    for path in sorted((folder / "configs").glob("*.json")):
        config = json.loads(path.read_text(encoding="utf-8"))
        entry = {key: config[key] for key in CONFIG_KEYS}
        expected.append({"path": f"configs/{path.name}", **entry})
    assert data["configs"] == expected
    assert set(data["defaults"]) == {"bind_host", "bind_port", "join_host"}


@pytest.mark.parametrize(
    "bad_path",
    ["../x.json", "<absolute>", "president.json", "configs/../x.json", "x.json"],
)
def test_host_accepts_only_a_listed_path(launch, folder, bad_path):
    if bad_path == "<absolute>":
        bad_path = str(folder / "configs" / "president.json")
    program = launch()
    assert_error(program.host(bad_path), 400, "UNKNOWN_CONFIG")


def test_host_and_join_answer_with_exactly_these_keys(launch):
    ann, bob = launch(), launch()
    hosted = ok(ann.host("configs/president.json"))
    assert set(hosted) == HOST_KEYS
    assert hosted["username"] == "Ann"
    assert hosted["is_host"] is True
    assert hosted["game_name"] == "president"
    assert hosted["join_address"] == f"{hosted['host']}:{hosted['port']}"

    joined = ok(bob.join(hosted))
    assert set(joined) == HOST_KEYS - {"game_name"}
    assert joined["username"] == "Bob"
    assert joined["is_host"] is False
    assert joined["join_address"] == hosted["join_address"]
    assert joined["player_id"] != hosted["player_id"]

    with ann.page() as page:
        assert page.info() == {**hosted, "connected": True}
    with bob.page() as page:
        assert page.info() == {**joined, "connected": True, "game_name": None}


def test_join_to_a_port_nobody_listens_on_is_400(launch):
    program = launch()
    # Bound but not listening: refused, and no other program can take the port.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as dead:
        dead.bind(("127.0.0.1", 0))
        target = {"host": "127.0.0.1", "port": dead.getsockname()[1]}
        assert_error(program.join(target), 400, "CONNECT_FAILED")


def test_host_on_a_port_in_use_is_400(launch):
    program = launch()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        body = {
            "config_path": "configs/president.json",
            "username": "Ann",
            "bind_port": taken.getsockname()[1],
        }
        assert_error(program.post("/api/host", body), 400, "HOST_FAILED")


def test_only_the_page_itself_needs_no_token(launch):
    program = launch()
    page = program.get("/", token=False)
    assert page.status_code == 200, f"expected the page without a token: {page.text}"
    assert "text/html" in page.headers["content-type"]
    assert program.token not in page.text
    assert_error(program.get("/api/configs", token=False), 401, "UNAUTHORIZED")
    body = {"config_path": "configs/president.json", "username": "Ann"}
    assert_error(program.post("/api/host", body, token=False), 401, "UNAUTHORIZED")
    foreign = program.post("/api/host", body, origin="http://example.invalid")
    assert_error(foreign, 403, "FORBIDDEN_ORIGIN")


def test_shutdown_is_answered_202_scheduled(launch):
    program = launch()
    response = program.post("/api/shutdown")
    assert response.status_code == 202
    assert response.json() == {"scheduled": True}
    assert program.process.wait(timeout=WAIT) == 0, "expected exit code 0"


def test_host_again_after_leaving_without_a_restart(launch):
    program = launch()
    with program.page() as page:
        assert page.info() == IDLE
        ok(program.host("configs/president.json"))
        page.until("SESSION_INFO", lambda info: info["connected"])
        again = program.host("configs/taki.json")
        assert_error(again, 400, "ALREADY_CONNECTED")
        page.send("LEAVE")
        left = page.until("SESSION_INFO", lambda info: not info["connected"])
        assert left == IDLE
        assert ok(program.host("configs/taki.json"))["game_name"] == "taki"
        info = page.until("SESSION_INFO", lambda info: info["connected"])
        assert info["game_name"] == "taki"


def test_a_joiner_is_told_when_the_host_leaves_and_can_host(launch):
    ann, bob = launch(), launch()
    hosted = ok(ann.host("configs/president.json"))
    ok(bob.join(hosted))
    with ann.page() as ann_page, bob.page() as bob_page:
        ann_page.until("LOBBY_UPDATE", lambda lobby: len(lobby["players"]) == 2)
        ann_page.send("LEAVE")
        ann_page.until("SESSION_INFO", lambda info: not info["connected"])
        bob_page.until("LOCAL_DISCONNECT")
        assert ok(bob.host("configs/president.json"))["is_host"] is True


def test_a_page_refresh_keeps_the_game(launch):
    program = launch()
    hosted = ok(program.host("configs/president.json"))
    with program.page() as page:
        page.info()
    # What a page sends as it unloads, followed at once by the reloaded page.
    assert program.post("/api/shutdown").status_code == 202
    with program.page() as page:
        assert page.info() == {**hosted, "connected": True}
        # Longer than the 2.5 s grace time.
        with pytest.raises(subprocess.TimeoutExpired):
            program.process.wait(timeout=4)
    with program.page() as page:
        assert page.info()["connected"] is True


def test_the_finished_state_comes_right_before_game_over(launch):
    ann, bob = launch(), launch()
    hosted = ok(ann.host("configs/one_card.json"))
    ok(bob.join(hosted))
    with ann.page() as ann_page, bob.page() as bob_page:
        pages = (ann_page, bob_page)
        ann_page.until("LOBBY_UPDATE", lambda lobby: len(lobby["players"]) == 2)
        ann_page.send("START_GAME")
        states = [page.until("STATE_UPDATE") for page in pages]
        turn = 0 if states[0]["active_player_id"] == states[0]["you"]["player_id"] else 1
        card = states[turn]["you"]["hand"][0]["card_id"]
        pages[turn].send(
            "ACTION", {"action_type": "play", "payload": {"card_ids": [card]}}
        )
        winner = states[turn]["you"]["player_id"]
        for seat, page in enumerate(pages):
            over = page.until("GAME_OVER")
            assert over["winner_id"] == winner
            last = page.log[-2]
            assert last["type"] == "STATE_UPDATE", f"before GAME_OVER came {last}"
            assert last["payload"]["phase"] == "FINISHED", (
                "expected the finished state right before GAME_OVER"
            )
            # Each player gets their own view: the winner's hand is empty.
            assert last["payload"]["you"]["player_id"] == states[seat]["you"]["player_id"]
            assert len(last["payload"]["you"]["hand"]) == (0 if seat == turn else 1)

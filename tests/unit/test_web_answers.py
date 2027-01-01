"""The web server's answers, Leave, refresh and the last state before game over."""

from __future__ import annotations

from contextlib import contextmanager
import json
import time

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient

from cardy.engine.adapter import make_engine
from cardy.ui.web.server import create_web_app
from cardy.ui.web.session import WebSessionBridge

TOKEN = "secret-token"
PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
SEVEN = {
    "player_id", "username", "host", "port", "join_address", "is_host", "game_name",
}
# Two cards, one each: the first card played wins.
CONFIG = {
    "game_name": "tiny", "deck_size": 2, "initial_hand_size": 1,
    "min_players": 2, "max_players": 2,
}


class Program:
    """One Cardy program: a bridge, its app and a client for it."""

    def __init__(self, config_dir):
        self.bridge = WebSessionBridge(engine_factory=make_engine)
        self.shutdowns = []
        self.app = create_web_app(
            self.bridge,
            token=TOKEN,
            port=PORT,
            config_dir=config_dir,
            on_shutdown=lambda: self.shutdowns.append(True),
        )
        self.client = TestClient(
            self.app,
            base_url=ORIGIN,
            headers={"X-Cardy-Token": TOKEN, "Origin": ORIGIN},
        )

    def post(self, path, body=None):
        return self.client.post(path, json=body)

    def host(self, username="Ann", **extra):
        body = {"username": username, "config_path": "configs/tiny.json", **extra}
        return self.post("/api/host", body)

    def join(self, hosted, username="Bob"):
        body = {"username": username, "host": hosted["host"], "port": hosted["port"]}
        return self.post("/api/join", body)

    @contextmanager
    def socket(self):
        url = f"ws://127.0.0.1:{PORT}/ws?token={TOKEN}"
        with self.client.websocket_connect(url) as socket:
            yield socket
            # Leaving the block cancels the app call, so let it end by itself.
            socket.close()
            deadline = time.monotonic() + 5
            while self.app.state.shutdown.browsers and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)


def until(socket, kind, wanted=lambda payload: True):
    """Read until a *kind* message that is *wanted*. Return all that was read."""
    seen = []
    while True:
        seen.append(socket.receive_json())
        if seen[-1]["type"] == kind and wanted(seen[-1]["payload"]):
            return seen


@pytest.fixture
def config_dir(tmp_path):
    folder = tmp_path / "configs"
    folder.mkdir()
    (folder / "tiny.json").write_text(json.dumps(CONFIG))
    (tmp_path / "x.json").write_text(json.dumps(CONFIG))
    return folder


@pytest.fixture
def program(config_dir):
    programs = []

    def make():
        made = Program(config_dir)
        made.client.__enter__()  # one event loop for all requests and the timer
        programs.append(made)
        return made

    yield make
    for made in programs:
        made.bridge.disconnect()
        made.client.__exit__(None, None, None)


def test_config_entries(program):
    body = program().client.get("/api/configs").json()
    assert body["configs"] == [{"path": "configs/tiny.json", **CONFIG}]
    assert set(body["defaults"]) == {"bind_host", "bind_port", "join_host"}


def test_host_join_and_session_info_answers(program):
    first, second = program(), program()
    with first.socket() as ws:
        idle = ws.receive_json()["payload"]
    assert idle == {"connected": False, "is_host": False} | dict.fromkeys(
        SEVEN - {"is_host"}
    )

    response = first.host()
    assert response.status_code == 200
    hosted = response.json()
    assert set(hosted) == SEVEN
    assert hosted["is_host"] is True and hosted["game_name"] == "tiny"
    assert hosted["join_address"] == f"{hosted['host']}:{hosted['port']}"
    with first.socket() as ws:
        assert ws.receive_json()["payload"] == {"connected": True, **hosted}

    joined = second.join(hosted).json()
    assert set(joined) == SEVEN - {"game_name"}
    assert joined["is_host"] is False
    assert joined["join_address"] == hosted["join_address"]
    with second.socket() as ws:
        info = ws.receive_json()["payload"]
    assert info == {"connected": True, "game_name": None, **joined}


def test_join_answers_when_the_bridge_names_no_game(program, monkeypatch):
    app = program()
    joined = {
        "player_id": "p2", "username": "Bob", "host": "127.0.0.1", "port": 1,
        "join_address": "127.0.0.1:1", "is_host": False,
    }
    monkeypatch.setattr(app.bridge, "join", lambda *args: {"connected": True, **joined})
    response = app.join({"host": "127.0.0.1", "port": 1})
    assert (response.status_code, response.json()) == (200, joined)


def test_only_a_listed_path_is_hosted(program, config_dir):
    app = program()
    for path in (
        "../x.json",
        "configs/../x.json",
        "configs/../configs/tiny.json",
        str(config_dir / "tiny.json"),
        "tiny.json",
    ):
        response = app.post("/api/host", {"username": "Ann", "config_path": path})
        assert response.status_code == 400, path
        assert response.json() == {"code": "UNKNOWN_CONFIG", "message": "Unknown config."}
    assert app.host().status_code == 200


def test_every_http_error_has_code_and_message(program):
    app = program()
    answers = [
        (app.client.get("/api/configs", headers={"X-Cardy-Token": "no"}), 401),
        (app.client.get("/api/configs", headers={"Origin": "http://evil.test"}), 403),
        (app.client.get("/nowhere"), 404),
        (app.client.get("/static/nowhere.js"), 404),
        (app.client.get("/api/host"), 405),
        (app.post("/api/host", {"username": "Ann"}), 400),
        (app.join({"host": "127.0.0.1", "port": 1}), 400),
        (app.host(bind_host="203.0.113.1"), 400),
        (app.host(username=""), 400),
    ]
    for response, status in answers:
        assert response.status_code == status, response.text
        assert set(response.json()) == {"code", "message"}


def test_page_needs_no_token_and_shutdown_says_scheduled(program):
    app = program()
    page = TestClient(app.app, base_url=ORIGIN).get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    response = app.post("/api/shutdown")
    assert (response.status_code, response.json()) == (202, {"scheduled": True})


def test_host_can_host_again_after_leave(program):
    app = program()
    hosted = app.host().json()
    again = app.host()
    assert (again.status_code, again.json()["code"]) == (400, "ALREADY_CONNECTED")
    for _ in range(2):
        with app.socket() as ws:
            ws.send_json({"type": "LEAVE", "payload": {}})
            until(ws, "SESSION_INFO", lambda info: info["connected"] is False)
        # The same port: the old server has stopped.
        response = app.host(bind_port=hosted["port"])
        assert response.status_code == 200, response.text


def test_joiner_can_host_and_join_again_after_leave(program):
    first, second = program(), program()
    hosted = first.host().json()
    assert second.join(hosted).status_code == 200

    def leave():
        with second.socket() as ws:
            ws.send_json({"type": "LEAVE", "payload": {}})
            until(ws, "SESSION_INFO", lambda info: info["connected"] is False)

    leave()
    own = second.host("Bob")
    assert own.status_code == 200, own.text
    leave()
    assert second.join(hosted).status_code == 200


def test_a_refresh_keeps_the_game(program):
    app = program()
    assert app.app.state.shutdown.grace_seconds == 2.5
    app.host()
    with app.socket() as ws:
        ws.receive_json()
    app.post("/api/shutdown")
    time.sleep(1.0)
    with app.socket() as ws:
        assert ws.receive_json()["payload"]["connected"] is True
        time.sleep(2.0)
        assert app.bridge.session_info()["connected"] is True
    assert app.shutdowns == []


@pytest.mark.parametrize("ending", ["win", "forfeit"])
def test_finished_state_comes_right_before_game_over(program, ending):
    first, second = program(), program()
    hosted = first.host().json()
    second.join(hosted)
    with first.socket() as one, second.socket() as two:
        until(one, "LOBBY_UPDATE", lambda lobby: len(lobby["players"]) == 2)
        one.send_json({"type": "START_GAME", "payload": {}})
        states = [until(ws, "STATE_UPDATE")[-1]["payload"] for ws in (one, two)]
        watchers = [one, two]
        if ending == "forfeit":
            two.send_json({"type": "LEAVE", "payload": {}})
            watchers = [one]
        else:
            actor, state = next(
                (ws, state)
                for ws, state in zip((one, two), states)
                if state["you"]["available_actions"]
            )
            action = state["you"]["available_actions"][0]
            cards = {"card_ids": [state["you"]["hand"][0]["card_id"]]}
            actor.send_json(
                {
                    "type": "ACTION",
                    "payload": {"action_type": action["action_type"], "payload": cards},
                }
            )
        for ws in watchers:
            before, over = until(ws, "GAME_OVER")[-2:]
            assert before["type"] == "STATE_UPDATE"
            assert before["payload"]["phase"] == "FINISHED"
            assert over["payload"]["winner_id"] == before["payload"]["winner_id"]

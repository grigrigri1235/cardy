"""Web server for the browser UI (#139)."""

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("starlette")
pytest.importorskip("uvicorn")
httpx = pytest.importorskip("httpx")

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from cardy.ui.web import server
from cardy.ui.web.session import BridgeError, WebSessionBridge
from tests.doubles.fake_engine import FakeGameEngine

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "secret-token"
PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
AUTH = {"X-Cardy-Token": TOKEN, "Origin": ORIGIN}
INFO = {"type": "SESSION_INFO", "payload": {"connected": False}}
JOINED = {
    "player_id": "player-1", "username": "a", "host": "127.0.0.1", "port": 5,
    "join_address": "127.0.0.1:5", "is_host": False,
}
HOSTED = {**JOINED, "is_host": True, "game_name": "sample"}


class Bridge:
    def __init__(self) -> None:
        self.calls = []
        self.error = None
        self.browsers = []

    def _record(self, result, *call):
        self.calls.append(call)
        if self.error:
            raise self.error
        return dict(result)

    def host(self, path, username, **kwargs):
        return self._record(HOSTED, "host", Path(path).name, username, kwargs)

    def join(self, host, port, username):
        return self._record(JOINED, "join", host, port, username)

    def disconnect(self):
        self.calls.append(("disconnect",))

    def send(self, message):
        if not isinstance(message, dict):
            return {"type": "ERROR", "payload": {"code": "INVALID_WS_MESSAGE"}}
        self.calls.append(("send", message))
        return None

    def subscribe(self, loop, queue):
        self.browsers.append(queue)
        queue.put_nowait(INFO)

    def unsubscribe(self, queue):
        self.browsers.remove(queue)


@pytest.fixture
def bridge():
    return Bridge()


@pytest.fixture(autouse=True)
def static(tmp_path, monkeypatch):
    folder = tmp_path / "static"
    folder.mkdir()
    (folder / "index.html").write_text("<p>page</p>")
    (folder / "app.js").write_text("export {};")
    (tmp_path / "secret.txt").write_text("secret")
    (folder / "link.txt").symlink_to(tmp_path / "secret.txt")
    monkeypatch.setattr(server, "STATIC_DIR", folder)
    return folder


def make(bridge, **kwargs):
    kwargs.setdefault("config_dir", ROOT / "configs")
    app = server.create_web_app(bridge, token=TOKEN, port=PORT, **kwargs)
    return TestClient(app, base_url=ORIGIN)


def test_page_needs_no_token_and_refuses_wrong_origin(bridge):
    client = make(bridge)
    assert client.get(f"/?token={TOKEN}").text == "<p>page</p>"
    assert client.get("/").text == "<p>page</p>"
    assert client.get("/api/configs?token=%C3%A9").status_code == 401
    wrong = client.get(f"/?token={TOKEN}", headers={"Origin": "http://evil.test"})
    assert wrong.status_code == 403
    assert wrong.json()["code"] == "FORBIDDEN_ORIGIN"
    local = {"Origin": f"http://localhost:{PORT}"}
    assert client.get(f"/?token={TOKEN}", headers=local).status_code == 200
    # The header counts when both are sent.
    bad = client.get(f"/api/configs?token={TOKEN}", headers={"X-Cardy-Token": "x"})
    assert bad.status_code == 401


def test_static_files(bridge):
    client = make(bridge)
    response = client.get("/static/app.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")


@pytest.mark.parametrize(
    "path",
    ["nope.js", "..%2Fsecret.txt", "%2E%2E/secret.txt", "..%5Csecret.txt",
     "link.txt", "%00", "%2Fetc%2Fpasswd", ""],
)
def test_static_never_leaves_its_folder(bridge, path):
    assert make(bridge).get(f"/static/{path}").status_code == 404


@pytest.mark.parametrize(
    "path",
    ["%5C%5Cevil.example%5Cshare%5Cx", "//evil.example/share/x", "C:/evil.example"],
)
def test_static_request_text_is_not_looked_up(bridge, monkeypatch, path):
    client = make(bridge)
    looked_up = []
    for name in ("stat", "lstat"):

        def spy(target, *args, real=getattr(os, name), **kwargs):
            looked_up.append(str(target))
            return real(target, *args, **kwargs)

        monkeypatch.setattr(os, name, spy)
    assert client.get(f"/static/{path}").status_code == 404
    assert [seen for seen in looked_up if "evil.example" in seen] == []


def test_static_file_in_a_subfolder(bridge, static):
    (static / "sub").mkdir()
    (static / "sub" / "part.js").write_text("export {};")
    response = make(bridge).get("/static/sub/part.js")
    assert response.text == "export {};"
    assert response.headers["content-type"].startswith("text/javascript")


def test_post_needs_an_allowed_origin(bridge):
    client = make(bridge)
    headers = {"X-Cardy-Token": TOKEN}
    assert client.post("/api/disconnect", headers=headers).status_code == 403
    assert client.post("/api/disconnect", headers={"Origin": ORIGIN}).status_code == 401
    assert client.post("/api/disconnect", headers=AUTH).json() == {"ok": True}
    assert bridge.calls == [("disconnect",)]


def test_configs(bridge):
    client = make(bridge, default_bind_port=9, default_join_host="j")
    data = client.get("/api/configs", headers=AUTH).json()
    assert [c["path"] for c in data["configs"]] == [
        "configs/president.json", "configs/sample.json", "configs/taki.json"
    ]
    for entry in data["configs"]:
        raw = json.loads((ROOT / entry["path"]).read_text(encoding="utf-8"))
        assert set(entry) == {
            "path", "game_name", "min_players", "max_players",
            "deck_size", "initial_hand_size",
        }
        assert entry["deck_size"] == raw["deck_size"]
        assert entry["initial_hand_size"] == raw["initial_hand_size"]
    assert data["defaults"] == {
        "bind_host": "127.0.0.1", "bind_port": 9, "join_host": "j"
    }


def test_host_and_join(bridge):
    client = make(bridge)
    body = {"config_path": "configs/sample.json", "username": "a"}
    assert client.post("/api/host", json=body, headers=AUTH).json() == HOSTED
    body = {"host": "h", "port": 5, "username": "b"}
    assert client.post("/api/join", json=body, headers=AUTH).json() == JOINED
    assert bridge.calls == [
        ("host", "sample.json", "a", {"bind_host": "127.0.0.1", "bind_port": 0}),
        ("join", "h", 5, "b"),
    ]


@pytest.mark.parametrize(
    "url, content, status, code",
    [
        ("/api/host", '{"config_path": "../pyproject.toml", "username": "a"}', 400, "UNKNOWN_CONFIG"),
        ("/api/host", '{"config_path": 1, "username": "a"}', 400, "INVALID_REQUEST"),
        ("/api/host", '{"config": "configs/sample.json", "username": "a"}', 400, "INVALID_REQUEST"),
        ("/api/host", "[]", 400, "INVALID_REQUEST"),
        ("/api/join", "nope", 400, "INVALID_REQUEST"),
        ("/api/join", '{"host": "h", "port": true, "username": "a"}', 400, "INVALID_REQUEST"),
        ("/api/join", '{"host": "h", "port": 0, "username": "a"}', 400, "INVALID_REQUEST"),
        ("/api/join", '"' + "x" * 70000 + '"', 400, "INVALID_REQUEST"),
    ],
)
def test_bad_requests(bridge, url, content, status, code):
    response = make(bridge).post(url, content=content, headers=AUTH)
    assert (response.status_code, response.json()["code"]) == (status, code)
    assert set(response.json()) == {"code", "message"}
    assert bridge.calls == []


@pytest.mark.parametrize("code", ["ALREADY_CONNECTED", "LOBBY_FULL"])
def test_bridge_errors(bridge, code):
    bridge.error = BridgeError(code, "no")
    body = {"host": "h", "port": 5, "username": "b"}
    response = make(bridge).post("/api/join", json=body, headers=AUTH)
    assert response.status_code == 400
    assert response.json() == {"code": code, "message": "no"}


@pytest.mark.parametrize(
    "query, origin, code",
    [("", ORIGIN, 4401), (f"?token={TOKEN}", None, 4403),
     (f"?token={TOKEN}", "http://evil.test", 4403)],
)
def test_websocket_refusals(bridge, query, origin, code):
    headers = {"Origin": origin} if origin else {}
    with make(bridge).websocket_connect(f"/ws{query}", headers=headers) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == code
    assert bridge.browsers == []


def connect(client):
    return client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN})


def test_websocket_messages(bridge):
    with connect(make(bridge)) as ws:
        assert ws.receive_json() == INFO
        for send, data in ((ws.send_text, "nope"), (ws.send_bytes, b"{}"),
                           (ws.send_text, "[" * 50000)):
            send(data)
            assert ws.receive_json()["payload"]["code"] == "INVALID_WS_MESSAGE"
        ws.send_json({"type": "START_GAME"})
        ws.send_text("x" * (server.MAX_WS_MESSAGE_BYTES + 1))
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1009
    assert bridge.calls == [("send", {"type": "START_GAME"})]
    assert bridge.browsers == []


def test_oversized_action_over_real_server_keeps_socket_and_game(monkeypatch):
    connect_ws = pytest.importorskip("websockets.sync.client").connect
    servers, urls, printed = [], [], threading.Event()
    real_run = server.uvicorn.Server.run

    def run(self, sockets=None):
        servers.append(self)
        real_run(self, sockets=sockets)

    def output(line):
        urls.append(line.removeprefix("Cardy web UI: "))
        printed.set()

    monkeypatch.setattr(server.uvicorn.Server, "run", run)
    thread = threading.Thread(
        target=server.run_web_app,
        kwargs={
            "engine_factory": lambda config: FakeGameEngine(),
            "open_browser": False,
            "output_fn": output,
            "config_dir": ROOT / "configs",
        },
        daemon=True,
    )
    thread.start()
    guest = WebSessionBridge()
    try:
        assert printed.wait(5)
        url = urlsplit(urls[0])
        origin = f"http://{url.netloc}"
        token = parse_qs(url.query)["token"][0]
        info = httpx.post(
            f"{origin}/api/host",
            json={"config_path": "configs/sample.json", "username": "ann"},
            headers={"X-Cardy-Token": token, "Origin": origin},
        ).json()
        guest.join(info["host"], info["port"], "bob")
        with connect_ws(f"ws://{url.netloc}/ws?{url.query}", origin=origin) as ws:

            def until(msg_type):
                while True:
                    message = json.loads(ws.recv(timeout=5))
                    if message["type"] == msg_type:
                        return message["payload"]

            def play(card_id):
                action = {"action_type": "play", "payload": {"card_ids": [card_id]}}
                ws.send(json.dumps({"type": "ACTION", "payload": action}))

            ws.send(json.dumps({"type": "START_GAME"}))
            until("STATE_UPDATE")
            # Over the TCP frame limit, but under the socket's hard limit.
            for size in (server.MAX_MESSAGE_BYTES, 200_000):
                play("x" * size)
                assert until("ERROR")["code"] == "INVALID_WS_MESSAGE"
            play("c-0-0")
            until("STATE_UPDATE")
    finally:
        guest.disconnect()
        if servers:
            servers[0].should_exit = True
        thread.join(10)
    assert not thread.is_alive()


def test_shutdown_without_a_browser(bridge):
    done = threading.Event()
    with make(bridge, on_shutdown=done.set, grace_seconds=0) as client:
        response = client.post(f"/api/shutdown?token={TOKEN}", headers={"Origin": ORIGIN})
        assert response.status_code == 202
        assert response.json() == {"scheduled": True}
        assert done.wait(5)
        assert bridge.calls == [("disconnect",)]


def test_new_browser_cancels_shutdown(bridge):
    done = threading.Event()
    with make(bridge, on_shutdown=done.set, grace_seconds=60) as client:
        client.post("/api/shutdown", headers=AUTH)
        timer = client.app.state.shutdown.timer
        with connect(client) as ws:
            ws.receive_json()
            assert timer.cancelled() or timer.cancelling()
    assert not done.is_set()


def test_run_prints_opens_and_ends_on_ctrl_c(monkeypatch):
    opened, lines, seen = [], [], []

    def run(self, sockets=None):
        seen.append((sockets[0].getsockname(), self.config.ws_max_size))
        raise KeyboardInterrupt

    monkeypatch.setattr(server.uvicorn.Server, "run", run)
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    assert server.run_web_app(output_fn=lines.append) == 0
    (host, port), limit = seen[0]
    assert host == "127.0.0.1" and limit == server.MAX_WS_MESSAGE_BYTES
    assert lines[0].startswith(f"Cardy web UI: http://127.0.0.1:{port}/?token=")
    assert opened == [lines[0].removeprefix("Cardy web UI: ")]


@pytest.mark.parametrize("port", [-1, 65536])
def test_bad_port(port):
    lines = []
    assert server.run_web_app(web_port=port, output_fn=lines.append) == 2
    assert lines[0].startswith("Error:")


def test_port_in_use():
    lines = []
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        code = server.run_web_app(
            web_port=busy.getsockname()[1], open_browser=False, output_fn=lines.append
        )
    assert code == 2 and lines[0].startswith("Error:")

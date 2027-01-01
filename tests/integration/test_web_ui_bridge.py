"""Acceptance tests for the web bridge (#149, #139), over real loopback TCP games."""

from __future__ import annotations

import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("starlette")
httpx = pytest.importorskip("httpx")

from starlette.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from cardy.networking.router import GameSessionRouter  # noqa: E402

TOKEN = "test-token-abc"
WAIT = 5.0

PLAIN_GAME = {
    "game_name": "bridge-plain",
    "deck_size": 4,
    "initial_hand_size": 2,
    "min_players": 2,
    "max_players": 2,
    "deck": [{"face": f"secretface-{n}"} for n in ("one", "two", "three", "four")],
}

CHOICE_GAME = {
    **PLAIN_GAME,
    "game_name": "bridge-choice",
    "rules": {
        "initial_vars": {"picked": None},
        "actions": {
            "play": {
                "label": "Play",
                "min_cards": 1,
                "max_cards": 1,
                "past_tense": "played",
                "effects": [
                    {"do": "move_cards"},
                    {"do": "request_choice", "choice_id": "pick"},
                ],
            }
        },
        "choices": {
            "pick": {
                "prompt": "Pick one",
                "options": ["left", "right"],
                "on_resolve": [{"do": "set_var", "name": "picked", "value": "choice"}],
            }
        },
        "public_state_view": [
            {"key": "picked", "label": "Picked", "value": "vars.picked"}
        ],
    },
}


class Browser:
    """One WebSocket; every received message is logged. Receives never hang."""

    def __init__(self, ws):
        self.ws = ws
        self.log = []

    def next(self):
        future = self.ws.portal.start_task_soon(self.ws._send_rx.receive)
        try:
            message = future.result(WAIT)
        except FutureTimeout:
            future.cancel()
            seen = [m["type"] for m in self.log]
            raise AssertionError(f"expected another message, got only {seen}") from None
        if message["type"] == "websocket.close":
            raise WebSocketDisconnect(message.get("code", 1000))
        data = json.loads(message["text"])
        self.log.append(data)
        return data

    def until(self, kind, match=lambda payload: True):
        while True:
            message = self.next()
            if message["type"] == kind and match(message["payload"]):
                return message["payload"]
            assert message["type"] != "ERROR" or kind == "ERROR", (
                f"expected {kind}, got ERROR {message['payload']}"
            )

    def send(self, kind, payload=None):
        self.ws.send_text(json.dumps({"type": kind, "payload": payload or {}}))

    def act(self, action_type, payload):
        self.send("ACTION", {"action_type": action_type, "payload": payload})


class SocketCalls:
    """Wraps the ASGI app to tell when each socket's app call has ended.

    Leaving a TestClient socket block sends the disconnect and cancels the app call
    at once. So close first, and leave the block only after the call has returned.
    """

    HEADER = "x-test-socket"

    def __init__(self, app):
        self.app = app
        self.ended = {}

    async def __call__(self, scope, receive, send):
        key = dict(scope.get("headers", ())).get(self.HEADER.encode())
        try:
            await self.app(scope, receive, send)
        finally:
            if key is not None:
                self.ended[key.decode()].set()

    @contextmanager
    def connect(self, client, url, headers):
        key = str(len(self.ended))
        ended = self.ended[key] = threading.Event()
        message = f"expected the app call of socket {key} to return within {WAIT} s"
        failure = None
        returned = True
        try:
            with client.websocket_connect(
                url, headers={**headers, self.HEADER: key}
            ) as ws:
                try:
                    yield ws
                except BaseException as error:
                    failure = error
                    raise
                finally:
                    ws.close()
                    returned = ended.wait(WAIT)
        finally:
            # The test's own error wins over anything raised while closing.
            if failure is not None:
                if not returned:
                    failure.add_note(message)
                raise failure
            if not returned:
                pytest.fail(message)


class Web:
    """One bridge with its app and test client."""

    def __init__(self, config_dir, port, **app_options):
        from cardy.engine.adapter import make_engine
        from cardy.ui.web.server import create_web_app
        from cardy.ui.web.session import WebSessionBridge

        self.port = port
        self.bridge = WebSessionBridge(engine_factory=make_engine)
        app = create_web_app(
            self.bridge, token=TOKEN, port=port, config_dir=config_dir, **app_options
        )
        self.calls = SocketCalls(app)
        self.client = TestClient(self.calls, base_url=f"http://127.0.0.1:{port}")
        self.origin = f"http://127.0.0.1:{port}"

    def get(self, path, token=TOKEN, origin=None):
        headers = {}
        if token is not None:
            headers["X-Cardy-Token"] = token
        if origin is not None:
            headers["Origin"] = origin
        return self.client.get(path, headers=headers)

    def post(self, path, body=None, token=TOKEN, origin="same", **kwargs):
        headers = {}
        if token is not None:
            headers["X-Cardy-Token"] = token
        if origin is not None:
            headers["Origin"] = self.origin if origin == "same" else origin
        if body is not None:
            kwargs["json"] = body
        return self.client.post(path, headers=headers, **kwargs)

    def socket(self, token=TOKEN, origin="same"):
        headers = {}
        if origin is not None:
            headers["origin"] = self.origin if origin == "same" else origin
        query = "" if token is None else f"?token={token}"
        # An absolute URL keeps the Host header equal to the real address.
        url = f"ws://127.0.0.1:{self.port}/ws{query}"
        return self.calls.connect(self.client, url, headers)

    def host(self, config="plain.json", username="Ann"):
        body = {"config_path": f"configs/{config}", "username": username}
        response = self.post("/api/host", body)
        assert response.status_code == 200, f"expected host 200, got {response.text}"
        return response.json()

    def join(self, port, username="Bob"):
        body = {"host": "127.0.0.1", "port": port, "username": username}
        response = self.post("/api/join", body)
        assert response.status_code == 200, f"expected join 200, got {response.text}"
        return response.json()


@pytest.fixture
def config_dir(tmp_path):
    folder = tmp_path / "configs"
    folder.mkdir()
    (folder / "plain.json").write_text(json.dumps(PLAIN_GAME), encoding="utf-8")
    (folder / "choice.json").write_text(json.dumps(CHOICE_GAME), encoding="utf-8")
    (folder / "broken.json").write_text("{not json", encoding="utf-8")
    return folder


@pytest.fixture
def make_web(config_dir):
    made = []

    def make(**options):
        web = Web(config_dir, 8700 + len(made), **options)
        web.client.__enter__()
        made.append(web)
        return web

    yield make
    for web in reversed(made):
        try:
            web.bridge.disconnect()
        finally:
            web.client.__exit__(None, None, None)


@pytest.fixture
def web(make_web):
    return make_web()


def hand(state):
    return {card["card_id"]: card["attributes"]["face"] for card in state["you"]["hand"]}


def start_game(make_web, config="plain.json"):
    """Host and join, start, and return the two webs, sockets and first states."""
    ann, bob = make_web(), make_web()
    info = ann.host(config)
    with ann.socket() as ann_ws:
        a = Browser(ann_ws)
        assert a.next()["type"] == "SESSION_INFO"
        first = a.next()
        assert first["type"] == "LOBBY_UPDATE", f"expected lobby replay, got {first}"
        bob.join(info["port"])
        with bob.socket() as bob_ws:
            b = Browser(bob_ws)
            assert b.next()["type"] == "SESSION_INFO"
            assert b.next()["type"] == "LOBBY_UPDATE"
            a.until("LOBBY_UPDATE", lambda p: len(p["players"]) == 2)
            a.send("START_GAME")
            states = (a.until("STATE_UPDATE"), b.until("STATE_UPDATE"))
            yield ann, bob, a, b, states


@pytest.fixture
def game(make_web):
    yield from start_game(make_web)


def turn_order(a, b, states):
    """(mover, its state), (other, its state) for the active player."""
    pairs = [(a, states[0]), (b, states[1])]
    if states[0]["active_player_id"] != states[0]["you"]["player_id"]:
        pairs.reverse()
    return pairs


def assert_hidden(browser, cards):
    text = json.dumps(browser.log)
    for card_id, face in cards.items():
        assert f'"{card_id}"' not in text, f"hidden card id {card_id} reached a browser"
        assert face not in text, f"hidden card attribute {face} reached a browser"


def finish_plain_game(a, b, states):
    (first, s1), (second, s2) = turn_order(a, b, states)
    first.act("play", {"card_ids": [next(iter(hand(s1)))]})
    first.until("STATE_UPDATE")
    second.until("STATE_UPDATE")
    second.act("play", {"card_ids": [next(iter(hand(s2)))]})
    first.until("STATE_UPDATE")
    second.until("STATE_UPDATE")
    first.act("play", {"card_ids": [list(hand(s1))[1]]})
    return first.until("GAME_OVER"), second.until("GAME_OVER")


class TestFullGame:
    def test_host_join_lobby_turn_error_and_game_over(self, game):
        _, _, a, b, states = game
        (first, s1), (second, s2) = turn_order(a, b, states)
        mine, theirs = hand(s1), hand(s2)
        assert len(mine) == len(theirs) == 2, "expected two cards each"
        assert_hidden(first, theirs)
        assert_hidden(second, mine)

        second.act("play", {"card_ids": [next(iter(theirs))]})
        assert second.until("ERROR")["code"] == "OUT_OF_TURN"

        played = next(iter(mine))
        first.act("play", {"card_ids": [played]})
        after = first.until("STATE_UPDATE")
        assert played not in hand(after), "expected the played card to leave the hand"
        assert second.until("STATE_UPDATE")["table"]["top_card"]["card_id"] == played

        second.act("play", {"card_ids": [next(iter(theirs))]})
        first.until("STATE_UPDATE")
        second.until("STATE_UPDATE")
        unplayed = list(mine)[1]
        assert_hidden(second, {unplayed: mine[unplayed]})
        first.act("play", {"card_ids": [unplayed]})
        winner = s1["you"]["player_id"]
        for browser in (first, second):
            assert browser.until("GAME_OVER")["winner_id"] == winner
            last = browser.log[-2]
            assert last["type"] == "STATE_UPDATE", f"expected a last state, got {last}"
            assert last["payload"]["phase"] == "FINISHED"
            assert last["payload"]["you"]["available_actions"] == []
        assert hand(first.log[-2]["payload"]) == {}, "expected an empty winning hand"

        # The loser's last card is never played, so the winner never sees it.
        kept = list(theirs)[1]
        assert_hidden(first, {kept: theirs[kept]})

    def test_start_errors_reach_the_browser(self, make_web):
        ann, bob = make_web(), make_web()
        info = ann.host()
        with ann.socket() as ann_ws:
            a = Browser(ann_ws)
            a.send("START_GAME")
            assert a.until("ERROR")["code"] == "NOT_ENOUGH_PLAYERS"
            bob.join(info["port"])
            with bob.socket() as bob_ws:
                b = Browser(bob_ws)
                b.send("START_GAME")
                assert b.until("ERROR")["code"] == "NOT_HOST"

    def test_browser_opened_before_hosting_gets_session_then_lobby(self, web):
        with web.socket() as ws:
            browser = Browser(ws)
            first = browser.next()
            assert first["type"] == "SESSION_INFO"
            assert first["payload"]["connected"] is False
            info = web.host()
            message = browser.next()
            assert message["type"] == "SESSION_INFO", f"got {message}"
            assert message["payload"]["connected"] is True
            assert message["payload"]["is_host"] is True
            assert message["payload"]["game_name"] == "bridge-plain"
            assert message["payload"]["port"] == info["port"]
            assert message["payload"]["join_address"] == info["join_address"]
            assert browser.next()["type"] == "LOBBY_UPDATE"


class TestAfterGameOver:
    def test_server_close_keeps_game_over_for_open_and_new_browsers(self, game):
        ann, _, a, b, states = game
        finish_plain_game(a, b, states)
        for browser in (a, b):
            dropped = browser.until("LOCAL_DISCONNECT")
            assert dropped["after_game_over"] is True

        with ann.socket() as ws:
            fresh = Browser(ws)
            replay = [fresh.next() for _ in range(5)]
        assert [m["type"] for m in replay] == [
            "SESSION_INFO",
            "LOBBY_UPDATE",
            "STATE_UPDATE",
            "GAME_OVER",
            "LOCAL_DISCONNECT",
        ]
        assert replay[2]["payload"]["phase"] == "FINISHED"
        assert replay[4]["payload"]["after_game_over"] is True

    def test_host_can_host_again_and_old_snapshot_is_gone(self, game):
        ann, _, a, b, states = game
        finish_plain_game(a, b, states)
        a.until("LOCAL_DISCONNECT")
        ann.host()
        with ann.socket() as ws:
            fresh = Browser(ws)
            assert [fresh.next()["type"] for _ in range(2)] == [
                "SESSION_INFO",
                "LOBBY_UPDATE",
            ]
            ann.bridge.handle_message({"type": "MARK", "payload": {}})
            assert fresh.next()["type"] == "MARK", "expected no old state or game over"


class TestSameSession:
    def test_refresh_and_second_browser_get_the_snapshot(self, game):
        ann, _, a, b, states = game
        with ann.socket() as ws:
            second = Browser(ws)
            replay = [second.next() for _ in range(3)]
            assert [m["type"] for m in replay] == [
                "SESSION_INFO",
                "LOBBY_UPDATE",
                "STATE_UPDATE",
            ]
            assert replay[2]["payload"] == states[0]
            assert_hidden(second, hand(states[1]))
            a.ws.close()  # F5 or a closed tab: the session must live on
            (first, s1), _ = turn_order(second, b, (replay[2]["payload"], states[1]))
            first.act("play", {"card_ids": [next(iter(hand(s1)))]})
            second.until("STATE_UPDATE")
            b.until("STATE_UPDATE")
            with ann.socket() as again:
                reloaded = Browser(again)
                assert reloaded.until("STATE_UPDATE") == second.log[-1]["payload"]

    def test_both_browsers_get_live_updates(self, web):
        web.host()
        with web.socket() as one, web.socket() as two:
            browsers = (Browser(one), Browser(two))
            for browser in browsers:
                browser.until("LOBBY_UPDATE")
            web.bridge.handle_message({"type": "MARK", "payload": {"n": 1}})
            for browser in browsers:
                assert browser.until("MARK") == {"n": 1}

    def test_unknown_future_message_passes_unchanged(self, web):
        with web.socket() as ws:
            browser = Browser(ws)
            browser.next()
            message = {"type": "FUTURE_PUSH", "payload": {"a": 1}}
            web.bridge.handle_message(message)
            assert browser.next() == message


class TestDisconnect:
    def test_api_disconnect_stops_the_server_and_can_repeat(self, make_web):
        ann, bob = make_web(), make_web()
        port = ann.host()["port"]
        bob.join(port)
        with ann.socket() as ann_ws, bob.socket() as bob_ws:
            a, b = Browser(ann_ws), Browser(bob_ws)
            a.until("LOBBY_UPDATE")
            b.until("LOBBY_UPDATE")
            for _ in range(2):
                response = ann.post("/api/disconnect")
                assert (response.status_code, response.json()) == (200, {"ok": True})
            a.until("SESSION_INFO", lambda p: p["connected"] is False)
            assert b.until("LOCAL_DISCONNECT")["after_game_over"] is False
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=WAIT).close()

    def test_leave_message_disconnects_and_clears_the_snapshot(self, web):
        web.host()
        with web.socket() as ws:
            browser = Browser(ws)
            browser.until("LOBBY_UPDATE")
            browser.send("LEAVE")
            browser.until("SESSION_INFO", lambda p: p["connected"] is False)
        with web.socket() as ws:
            fresh = Browser(ws)
            assert fresh.next()["payload"]["connected"] is False
            web.bridge.handle_message({"type": "MARK", "payload": {}})
            assert fresh.next()["type"] == "MARK", "expected an empty snapshot"

    @pytest.mark.parametrize("kind", ["START_GAME", "ACTION"])
    def test_game_message_without_session_is_not_connected(self, web, kind):
        with web.socket() as ws:
            browser = Browser(ws)
            browser.send(kind, {"action_type": "play"} if kind == "ACTION" else {})
            assert browser.until("ERROR")["code"] == "NOT_CONNECTED"


class TestShutdownTimer:
    def test_without_a_browser_on_shutdown_is_called_once(self, make_web):
        calls = []
        done = threading.Event()

        def on_shutdown():
            calls.append(1)
            done.set()

        web = make_web(on_shutdown=on_shutdown, grace_seconds=0.2)
        web.host()
        for _ in range(2):
            assert web.post("/api/shutdown", content=b"x").status_code == 202
        assert done.wait(WAIT), "expected on_shutdown after the grace time"
        done.clear()
        assert not done.wait(0.6), "expected only one on_shutdown call"
        assert len(calls) == 1
        with web.socket() as ws:
            assert Browser(ws).next()["payload"]["connected"] is False

    def test_new_browser_cancels_the_timer(self, make_web):
        done = threading.Event()
        web = make_web(on_shutdown=done.set, grace_seconds=0.5)
        web.host()
        assert web.post("/api/shutdown").status_code == 202
        with web.socket() as ws:
            browser = Browser(ws)
            browser.until("LOBBY_UPDATE")
            assert not done.wait(1.0), "expected the refresh to cancel the shutdown"


class TestTokenAndOrigin:
    @pytest.mark.parametrize("token", [None, "wrong"])
    @pytest.mark.parametrize(
        "method,path",
        [
            ("get", "/api/configs"),
            ("post", "/api/host"),
            ("post", "/api/join"),
            ("post", "/api/disconnect"),
            ("post", "/api/shutdown"),
        ],
    )
    def test_bad_token_is_401(self, web, method, path, token):
        response = getattr(web, method)(path, token=token)
        assert response.status_code == 401, f"{method} {path} with token {token!r}"
        assert response.json()["code"] == "UNAUTHORIZED"

    def test_token_in_query_works_and_header_wins(self, web):
        assert web.get(f"/api/configs?token={TOKEN}", token=None).status_code == 200
        assert web.get(f"/api/configs?token={TOKEN}", token="wrong").status_code == 401

    @pytest.mark.parametrize(
        "origin",
        [
            "http://evil.example",
            "null",
            "https://127.0.0.1:{port}",
            "http://127.0.0.1:1",
            "http://127.0.0.1:{port}.evil.example",
        ],
    )
    def test_wrong_origin_is_403_and_4403(self, web, origin):
        origin = origin.format(port=web.port)
        for response in (
            web.get("/", origin=origin),
            web.get("/api/configs", origin=origin),
            web.get("/static/app.js", origin=origin),
            web.post(
                "/api/host",
                {"config_path": "configs/plain.json", "username": "E"},
                origin=origin,
            ),
            web.post("/api/shutdown", origin=origin),
        ):
            assert response.status_code == 403, f"{response.url} from {origin!r}"
            assert response.json()["code"] == "FORBIDDEN_ORIGIN"
        self.assert_closed(web, 4403, origin=origin)

    def assert_closed(self, web, code, **options):
        # Entering works only if the socket is accepted before it is closed.
        with web.socket(**options) as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                Browser(ws).next()
        assert closed.value.code == code, f"expected close {code}"

    @pytest.mark.parametrize("token", [None, "wrong"])
    def test_bad_token_on_websocket_is_4401(self, web, token):
        self.assert_closed(web, 4401, token=token)

    def test_token_is_checked_before_origin(self, web):
        response = web.get("/api/configs", token="wrong", origin="http://evil.example")
        assert response.status_code == 401
        self.assert_closed(web, 4401, token="wrong", origin="http://evil.example")

    def test_missing_origin_is_allowed_on_get_only(self, web):
        assert web.get("/api/configs").status_code == 200
        assert web.post("/api/disconnect", origin=None).status_code == 403
        self.assert_closed(web, 4403, origin=None)

    def test_localhost_origin_is_allowed(self, web):
        origin = f"http://localhost:{web.port}"
        assert web.post("/api/disconnect", origin=origin).status_code == 200
        with web.socket(origin=origin) as ws:
            assert Browser(ws).next()["type"] == "SESSION_INFO"


class TestPagesAndConfigs:
    def test_index_page(self, web):
        response = web.get(f"/?token={TOKEN}", token=None)
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]

    def test_index_page_needs_no_token(self, web):
        response = web.get("/", token=None)
        assert response.status_code == 200, response.text
        assert "text/html" in response.headers["content-type"]

    def test_static_file_needs_no_token(self, web):
        assert web.get("/static/app.js", token=None).status_code == 200

    @pytest.mark.parametrize(
        "path",
        [
            "/static/nope.js",
            "/static/..%2fserver.py",
            "/static/%2e%2e/session.py",
            "/static/..%5cserver.py",
            "/static/%2fetc%2fpasswd",
        ],
    )
    def test_static_cannot_leave_its_folder(self, web, path):
        assert web.get(path, token=None).status_code == 404, path

    def test_configs_are_listed_sorted_without_broken_files(self, web):
        body = web.get("/api/configs").json()
        assert body["configs"] == [
            {
                "path": f"configs/{name}",
                "game_name": game,
                "min_players": 2,
                "max_players": 2,
                "deck_size": 4,
                "initial_hand_size": 2,
            }
            for name, game in (
                ("choice.json", "bridge-choice"),
                ("plain.json", "bridge-plain"),
            )
        ]
        assert set(body["defaults"]) == {"bind_host", "bind_port", "join_host"}

    @pytest.mark.parametrize(
        "name",
        [
            "configs/nope.json",
            "configs/broken.json",
            "../configs/plain.json",
            "../x.json",
            "plain.json",
            "{folder}/plain.json",
        ],
    )
    def test_only_listed_configs_can_be_hosted(self, web, config_dir, name):
        name = name.format(folder=config_dir.as_posix())
        response = web.post("/api/host", {"config_path": name, "username": "Ann"})
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "UNKNOWN_CONFIG"

    @pytest.mark.parametrize(
        "content", [b"{oops", b"[]", b"{}", b'{"config_path": 1, "username": "Ann"}']
    )
    def test_bad_request_body_is_400(self, web, content):
        response = web.post("/api/host", content=content)
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "INVALID_REQUEST"

    def test_second_host_is_400(self, web):
        web.host()
        body = {"config_path": "configs/plain.json", "username": "Ann"}
        response = web.post("/api/host", body)
        assert response.status_code == 400
        assert response.json()["code"] == "ALREADY_CONNECTED"


def test_joiner_gets_game_over_before_disconnect_when_host_leaves(
    make_web, monkeypatch
):
    leave = GameSessionRouter._handle_leave

    def slow_leave(router, conn, message):
        time.sleep(0.5)  # the server is slow to read the host's LEAVE
        leave(router, conn, message)

    monkeypatch.setattr(GameSessionRouter, "_handle_leave", slow_leave)
    with contextmanager(start_game)(make_web) as (ann, _, _, b, _):
        ann.bridge.disconnect()
        seen = []
        while "LOCAL_DISCONNECT" not in seen:
            seen.append(b.next()["type"])

    assert seen[-2:] == ["GAME_OVER", "LOCAL_DISCONNECT"]


class TestBrokenMessages:
    @pytest.mark.parametrize(
        "frame",
        [
            "not json",
            "[]",
            "5",
            "[" * 50_000,
            '{"payload": {}}',
            '{"type": "NOPE", "payload": {}}',
            '{"type": "ACTION"}',
            '{"type": "ACTION", "payload": {"action_type": "  "}}',
            '{"type": "ACTION", "payload": {"action_type": "play", "payload": []}}',
            '{"type": "START_GAME", "payload": 5}',
            b"\x00\xff",
        ],
        ids=lambda frame: repr(frame[:40]),
    )
    def test_error_goes_to_the_sender_and_socket_stays_open(self, web, frame):
        web.host()
        with web.socket() as one, web.socket() as two:
            sender, other = Browser(one), Browser(two)
            sender.until("LOBBY_UPDATE")
            other.until("LOBBY_UPDATE")
            if isinstance(frame, bytes):
                one.send_bytes(frame)
            else:
                one.send_text(frame)
            assert sender.until("ERROR")["code"] == "INVALID_WS_MESSAGE"
            web.bridge.handle_message({"type": "MARK", "payload": {}})
            assert other.next()["type"] == "MARK", "error must reach the sender only"
            sender.until("MARK")
            sender.send("START_GAME")
            assert sender.until("ERROR")["code"] == "NOT_ENOUGH_PLAYERS"

    def test_oversized_action_is_refused_and_the_game_goes_on(self, game):
        _, _, a, b, states = game
        (first, s1), _ = turn_order(a, b, states)
        first.act("play", {"card_ids": ["x" * 200_000]})
        first.until("ERROR")
        played = next(iter(hand(s1)))
        first.act("play", {"card_ids": [played]})
        assert played not in hand(first.until("STATE_UPDATE"))


class TestChoiceTurn:
    """Needs #144 (request_choice), which arrives later than the rest."""

    @pytest.fixture
    def game(self, make_web):
        yield from start_game(make_web, "choice.json")

    def test_play_then_choice_then_game_over(self, game):
        _, _, a, b, states = game
        (first, s1), (second, s2) = turn_order(a, b, states)
        mine, theirs = hand(s1), hand(s2)
        chooser_id = s1["you"]["player_id"]

        first.act("play", {"card_ids": [next(iter(mine))]})
        open_state = first.until("STATE_UPDATE")
        choice = open_state["pending_choice"]
        assert choice["player_id"] == chooser_id
        assert [o["value"] for o in choice["options"]] == ["left", "right"]
        seen = second.until("STATE_UPDATE")["pending_choice"]
        assert seen["options"] == [], "only the chooser may see the options"
        assert_hidden(second, {list(mine)[1]: mine[list(mine)[1]]})

        answer = {"choice_id": choice["choice_id"], "value": "up"}
        first.act("choose", answer)
        assert first.until("ERROR")["code"] == "INVALID_ACTION"
        first.act("choose", {**answer, "value": "left"})
        for browser in (first, second):
            state = browser.until("STATE_UPDATE")
            assert state["pending_choice"] is None
            assert state["public_state"]["fields"] == [
                {"key": "picked", "label": "Picked", "value": "left"}
            ]
            assert state["active_player_id"] == s2["you"]["player_id"]

        second.act("play", {"card_ids": [next(iter(theirs))]})
        again = second.until("STATE_UPDATE")["pending_choice"]
        first.until("STATE_UPDATE")
        second.act("choose", {"choice_id": again["choice_id"], "value": "right"})
        first.until("STATE_UPDATE")
        second.until("STATE_UPDATE")

        # The last card wins at once: no choice opens.
        first.act("play", {"card_ids": [list(mine)[1]]})
        for browser in (first, second):
            assert browser.until("GAME_OVER")["winner_id"] == chooser_id
            assert browser.log[-2]["type"] == "STATE_UPDATE"
            assert browser.log[-2]["payload"]["phase"] == "FINISHED"
        kept = list(theirs)[1]
        assert_hidden(first, {kept: theirs[kept]})


class TestRealServer:
    def test_listens_on_loopback_only_and_page_shutdown_ends_it(self, tmp_path):
        source = Path(__file__).resolve().parents[2] / "src"
        process = subprocess.Popen(
            [sys.executable, "-u", "-m", "cardy", "--ui", "web", "--no-browser"],
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(source)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        lines = queue.Queue()

        def read():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            output = ""
            found = None
            while found is None:
                line = lines.get(timeout=WAIT * 2)
                assert line is not None, f"expected the web UI address, got: {output}"
                output += line
                found = re.search(r"http://127\.0\.0\.1:(\d+)/\?token=([\w-]+)", line)
            port, token = int(found[1]), found[2]
            base = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base, trust_env=False, timeout=WAIT) as client:
                assert client.get(f"/?token={token}").status_code == 200
                # A server bound to every address would also answer here.
                with pytest.raises(OSError):
                    socket.create_connection(("127.0.0.2", port), timeout=1).close()
                response = client.post(
                    f"/api/shutdown?token={token}", headers={"Origin": base}
                )
                assert response.status_code == 202
            assert process.wait(timeout=WAIT * 2) == 0, "expected exit code 0"
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=WAIT)
            reader.join(timeout=WAIT)
            process.stdout.close()

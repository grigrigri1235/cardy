"""Web session bridge (#139): browser <-> game client, without a web server."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from cardy.networking.client import ClientError, ConnectionClosedError
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui.start_screen import StartScreenResult
from cardy.ui.web import session as session_module
from cardy.ui.web.session import BridgeError, WebSessionBridge
from tests.doubles.fake_engine import FakeGameEngine

ROOT = Path(__file__).resolve().parents[2]

LOBBY = {"type": "LOBBY_UPDATE", "payload": {"n": 1}}
STATE = {"type": "STATE_UPDATE", "payload": {"n": 2}}
OVER = {"type": "GAME_OVER", "payload": {"n": 3}}


class Loop:
    """Records thread-safe callbacks and runs them only when told to."""

    def __init__(self) -> None:
        self.pending = []
        self.closed = False

    def call_soon_threadsafe(self, fn, *args):
        if self.closed:
            raise RuntimeError("Event loop is closed")
        self.pending.append((fn, args))


class Browser:
    def __init__(self, bridge) -> None:
        self.loop = Loop()
        self.queue = asyncio.Queue()
        bridge.subscribe(self.loop, self.queue)

    def received(self) -> list:
        for fn, args in self.loop.pending:
            fn(*args)
        self.loop.pending.clear()
        items = []
        while not self.queue.empty():
            items.append(self.queue.get_nowait())
        return items

    def types(self) -> list[str]:
        return [item["type"] for item in self.received()]


class Client:
    def __init__(self, on_message, on_disconnect) -> None:
        self.on_message = on_message
        self.on_disconnect = on_disconnect
        self.is_connected = True
        self.username = "ann"
        self.player_id = "p1"
        self.sent = []
        self.queued = []
        self.closed = 0
        self.send_error = None

    def receive_from_server(self, msg_type, payload):
        msg = WireMessage(MessageType(msg_type), payload)
        self.queued.append(msg)
        self.on_message(msg)

    def drop(self, exc=None):
        self.is_connected = False
        self.on_disconnect(exc)

    def poll_messages(self):
        items, self.queued = self.queued, []
        return items

    def send_start_game(self):
        self._send(("start",))

    def send_action(self, action_type, payload=None):
        self._send(("action", action_type, payload))

    def _send(self, item):
        if self.send_error:
            raise self.send_error
        self.sent.append(item)

    def close(self):
        self.closed += 1
        self.is_connected = False


@pytest.fixture
def net(monkeypatch):
    """Replace join_game; ``net.during`` runs while the join is in progress."""

    class Net:
        clients: list[Client] = []
        during = None
        error = None

    def fake_join(host, port, username, *, connect_timeout, on_message, on_disconnect):
        if Net.error:
            raise Net.error
        client = Client(on_message, on_disconnect)
        Net.clients.append(client)
        if Net.during:
            Net.during(client)
        return StartScreenResult(
            mode="join", client=client, username=username, host=host, port=port
        )

    Net.clients = []
    monkeypatch.setattr(session_module, "join_game", fake_join)
    return Net


def joined(net):
    bridge = WebSessionBridge()
    bridge.join("h", 5, "ann")
    return bridge, net.clients[-1]


IDLE = {
    "connected": False, "username": None, "player_id": None, "host": None,
    "port": None, "join_address": None, "is_host": False, "game_name": None,
}


def test_new_browser_first_gets_session_info():
    browser = Browser(WebSessionBridge())
    assert browser.received() == [{"type": "SESSION_INFO", "payload": IDLE}]


def test_join_returns_info_and_sends_it_then_the_cached_snapshot(net):
    bridge = WebSessionBridge()
    browser = Browser(bridge)
    browser.received()
    seen_during = []

    def during(client):
        client.receive_from_server("LOBBY_UPDATE", {"n": 1})
        seen_during.extend(browser.received())

    net.during = during
    info = bridge.join("h", 5, "ann")

    expected = {
        "connected": True, "username": "ann", "player_id": "p1", "host": "h",
        "port": 5, "join_address": "h:5", "is_host": False, "game_name": None,
    }
    assert {**expected, **info} == expected
    assert {"username", "player_id", "host", "port", "join_address", "is_host"} <= set(info)
    assert seen_during == []
    assert browser.received() == [{"type": "SESSION_INFO", "payload": expected}, LOBBY]
    assert net.clients[0].queued == []


def test_messages_pass_through_and_client_queue_is_drained(net):
    bridge, client = joined(net)
    browser = Browser(bridge)
    browser.received()
    client.receive_from_server("STATE_UPDATE", {"n": 2})
    bridge.handle_message({"type": "SOMETHING_NEW", "payload": {"x": 1}})
    assert browser.received() == [STATE, {"type": "SOMETHING_NEW", "payload": {"x": 1}}]
    assert client.queued == []


def test_snapshot_order_and_dropped_connection(net):
    bridge, client = joined(net)
    for msg in (OVER, STATE, LOBBY):
        bridge.handle_message(msg)
    live = Browser(bridge)
    live.received()
    client.drop(ConnectionClosedError("gone"))

    lost = {"type": "LOCAL_DISCONNECT", "payload": {"reason": "gone", "after_game_over": True}}
    assert live.received() == [lost]
    items = Browser(bridge).received()
    assert items[0]["payload"]["connected"] is False
    assert items[1:] == [LOBBY, STATE, OVER, lost]


def test_closed_browser_does_not_stop_the_others():
    bridge = WebSessionBridge()
    gone, alive = Browser(bridge), Browser(bridge)
    alive.received()
    gone.loop.closed = True
    bridge.handle_message(STATE)
    assert alive.received() == [STATE]


def test_unsubscribed_browser_gets_nothing_more():
    bridge = WebSessionBridge()
    browser = Browser(bridge)
    browser.received()
    bridge.unsubscribe(browser.queue)
    bridge.handle_message(STATE)
    assert browser.received() == []


def test_client_thread_hands_over_to_the_event_loop():
    async def scenario():
        bridge = WebSessionBridge()
        queue = asyncio.Queue()
        bridge.subscribe(asyncio.get_running_loop(), queue)
        await queue.get()
        thread = threading.Thread(target=bridge.handle_message, args=(STATE,))
        thread.start()
        item = await asyncio.wait_for(queue.get(), timeout=5)
        thread.join()
        return item

    assert asyncio.run(scenario()) == STATE


def test_browser_commands_reach_the_client(net):
    bridge, client = joined(net)
    assert bridge.send({"type": "START_GAME"}) is None
    assert bridge.send({"type": "ACTION", "payload": {"action_type": "go"}}) is None
    assert bridge.send(
        {"type": "ACTION", "payload": {"action_type": "go", "payload": {"a": 1}}}
    ) is None
    assert client.sent == [("start",), ("action", "go", {}), ("action", "go", {"a": 1})]


@pytest.mark.parametrize(
    "message",
    [
        None,
        "text",
        [],
        {},
        {"type": 3},
        {"type": []},
        {"type": "JOIN", "payload": {}},
        {"type": "START_GAME", "payload": {"a": 1}},
        {"type": "LEAVE", "payload": []},
        {"type": "ACTION"},
        {"type": "ACTION", "payload": {"action_type": "  "}},
        {"type": "ACTION", "payload": {"action_type": "go", "payload": []}},
    ],
)
def test_malformed_browser_message_is_refused(net, message):
    bridge, client = joined(net)
    reply = bridge.send(message)
    assert reply["type"] == "ERROR"
    assert reply["payload"]["code"] == "INVALID_WS_MESSAGE"
    assert reply["payload"]["message"]
    assert client.sent == []


def test_commands_without_a_live_session_are_not_connected(net):
    assert WebSessionBridge().send({"type": "START_GAME"})["payload"]["code"] == "NOT_CONNECTED"
    bridge, client = joined(net)
    client.send_error = ConnectionClosedError("gone")
    assert bridge.send({"type": "START_GAME"})["payload"]["code"] == "NOT_CONNECTED"
    client.is_connected = False
    client.send_error = None
    assert bridge.send({"type": "START_GAME"})["payload"]["code"] == "NOT_CONNECTED"
    assert client.sent == []


@pytest.mark.parametrize("leave", [True, False])
def test_leaving_closes_clears_and_is_safe_twice(net, leave):
    bridge, client = joined(net)
    bridge.handle_message(STATE)
    browser = Browser(bridge)
    browser.received()

    if leave:
        assert bridge.send({"type": "LEAVE"}) is None
    else:
        bridge.disconnect()

    assert client.closed == 1
    assert browser.received() == [{"type": "SESSION_INFO", "payload": IDLE}]
    bridge.disconnect()
    assert client.closed == 1
    assert Browser(bridge).types() == ["SESSION_INFO"]


def test_late_callbacks_of_an_old_session_are_ignored(net):
    bridge, client = joined(net)
    bridge.disconnect()
    browser = Browser(bridge)
    browser.received()
    client.receive_from_server("STATE_UPDATE", {})
    client.drop()
    assert browser.received() == []


def test_second_join_is_refused_only_while_connected(net):
    bridge, client = joined(net)
    bridge.handle_message(STATE)
    with pytest.raises(BridgeError) as caught:
        bridge.join("h", 5, "ann")
    assert caught.value.code == "ALREADY_CONNECTED"

    client.drop()
    bridge.join("h", 5, "ann")
    assert client.closed == 1
    assert Browser(bridge).types() == ["SESSION_INFO"]


def test_join_while_another_is_running_is_refused(net):
    bridge = WebSessionBridge()
    codes = []

    def during(_client):
        with pytest.raises(BridgeError) as caught:
            bridge.join("h", 5, "bob")
        codes.append(caught.value.code)

    net.during = during
    bridge.join("h", 5, "ann")
    assert codes == ["ALREADY_CONNECTED"]


def test_disconnect_during_join_cancels_it(net):
    bridge = WebSessionBridge()
    net.during = lambda _client: bridge.disconnect()
    with pytest.raises(BridgeError) as caught:
        bridge.join("h", 5, "ann")
    assert caught.value.code == "CONNECT_FAILED"
    assert net.clients[0].closed == 1
    assert bridge.session_info() == IDLE


@pytest.mark.parametrize(
    "error, code",
    [
        (ClientError("full", code="LOBBY_FULL"), "LOBBY_FULL"),
        (ClientError("no", code="CONNECTION_FAILED"), "CONNECT_FAILED"),
        (ClientError("slow", code="TIMEOUT"), "CONNECT_FAILED"),
        (ValueError("bad name"), "CONNECT_FAILED"),
    ],
)
def test_join_failure_codes(net, error, code):
    bridge = WebSessionBridge()
    net.error = error
    with pytest.raises(BridgeError) as caught:
        bridge.join("h", 5, "ann")
    assert (caught.value.code, caught.value.message) == (code, str(error))
    net.error = None
    assert bridge.join("h", 5, "ann")["connected"] is True


def test_host_with_unloadable_config_fails(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    bridge = WebSessionBridge(engine_factory=lambda config: FakeGameEngine())
    with pytest.raises(BridgeError) as caught:
        bridge.host(bad, "ann")
    assert caught.value.code == "HOST_FAILED"
    assert caught.value.message


def test_host_and_join_over_loopback():
    async def until(queue, msg_type):
        while True:
            item = await asyncio.wait_for(queue.get(), timeout=5)
            if item["type"] == msg_type:
                return item

    async def scenario():
        loop = asyncio.get_running_loop()
        host = WebSessionBridge(engine_factory=lambda config: FakeGameEngine())
        guest = WebSessionBridge()
        host_queue, guest_queue = asyncio.Queue(), asyncio.Queue()
        host.subscribe(loop, host_queue)
        guest.subscribe(loop, guest_queue)
        try:
            info = host.host(ROOT / "configs" / "sample.json", "ann")
            hosted = host.session_info()
            guest.join(info["host"], info["port"], "bob")
            lobby = await until(guest_queue, "LOBBY_UPDATE")
            json.dumps(lobby)
            joined_as = guest.session_info()
            assert joined_as["is_host"] is False
            assert joined_as["game_name"] is None
            assert joined_as["join_address"] == hosted["join_address"]
            host.disconnect()
            await until(guest_queue, "LOCAL_DISCONNECT")
        finally:
            guest.disconnect()
            host.disconnect()
        return info, hosted

    info, hosted = asyncio.run(scenario())
    assert (hosted["is_host"], hosted["connected"]) == (True, True)
    assert hosted["game_name"] == json.loads(
        (ROOT / "configs" / "sample.json").read_text(encoding="utf-8")
    )["game_name"]
    assert info["join_address"] == f"{info['host']}:{info['port']}"


def test_session_imports_without_web_packages():
    code = (
        "import sys\n"
        "sys.modules['starlette'] = sys.modules['uvicorn'] = None\n"
        "import cardy.ui.web.session\n"
        "try:\n"
        "    from cardy.ui.web import run_web_app\n"
        "except ImportError:\n"
        "    print('ImportError')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "ImportError"

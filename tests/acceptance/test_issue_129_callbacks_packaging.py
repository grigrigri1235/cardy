"""Acceptance tests for issue #129: session callbacks, web extras and CI."""

from __future__ import annotations

import inspect
import json
import logging
import re
import subprocess
import sys
import threading
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cardy.networking.client import CardyClient
from cardy.protocol.messages import MessageType, WireMessage
from cardy.ui import start_screen
from tests.doubles.fake_engine import FakeGameEngine

ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 5.0


class Recorder:
    def __init__(self) -> None:
        self.messages: list[WireMessage] = []
        self.threads: set[int] = set()
        self.reasons: list[Exception | None] = []
        self.lobby = threading.Event()
        self.disconnected = threading.Event()

    def on_message(self, message: WireMessage) -> None:
        self.messages.append(message)
        self.threads.add(threading.get_ident())
        if message.type is MessageType.LOBBY_UPDATE:
            self.lobby.set()

    def on_disconnect(self, reason: Exception | None) -> None:
        self.reasons.append(reason)
        self.disconnected.set()

    def kwargs(self) -> dict[str, Any]:
        return {"on_message": self.on_message, "on_disconnect": self.on_disconnect}


@pytest.fixture
def sessions() -> Iterator[list]:
    opened: list = []
    yield opened
    for result in reversed(opened):
        result.client.close()
        if result.server is not None:
            result.server.stop()


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "game.json"
    path.write_text(
        json.dumps(
            {"deck_size": 52, "initial_hand_size": 1, "min_players": 2, "max_players": 4}
        ),
        encoding="utf-8",
    )
    return path


def host(sessions: list, config_path: Path, **kwargs: Any):
    result = start_screen.host_game(
        config_path, "Alice", engine_factory=lambda c: FakeGameEngine(config=c), **kwargs
    )
    sessions.append(result)
    return result


def join(sessions: list, server_session: Any, **kwargs: Any):
    result = start_screen.join_game(
        server_session.host, server_session.port, "Bob", **kwargs
    )
    sessions.append(result)
    return result


def next_lobby_update(client: CardyClient) -> WireMessage:
    for _ in range(10):
        message = client.receive(timeout=TIMEOUT)
        assert message is not None, "no LOBBY_UPDATE in the client queue"
        if message.type is MessageType.LOBBY_UPDATE:
            return message
    raise AssertionError("no LOBBY_UPDATE in the client queue")


@pytest.mark.parametrize("name", ["_start_host_session", "host_game", "join_game"])
def test_callbacks_are_optional_keyword_only(name: str) -> None:
    params = inspect.signature(getattr(start_screen, name)).parameters
    for callback in ("on_message", "on_disconnect"):
        assert callback in params, f"#129: {name} needs the {callback} argument"
        assert params[callback].kind is inspect.Parameter.KEYWORD_ONLY
        assert params[callback].default is None


def test_host_game_callback_sees_first_lobby_update(sessions, config_path) -> None:
    rec = Recorder()
    result = host(sessions, config_path, **rec.kwargs())
    assert rec.lobby.wait(TIMEOUT), "host on_message never got LOBBY_UPDATE"
    queued = next_lobby_update(result.client)
    assert queued in rec.messages, "receive() must still get the same messages"
    assert threading.get_ident() not in rec.threads, "runs on the receive thread"


def test_join_game_callback_sees_first_lobby_update(sessions, config_path) -> None:
    server = host(sessions, config_path)
    rec = Recorder()
    result = join(sessions, server, **rec.kwargs())
    assert rec.lobby.wait(TIMEOUT), "join on_message never got LOBBY_UPDATE"
    assert next_lobby_update(result.client) in rec.messages
    assert threading.get_ident() not in rec.threads


@pytest.mark.parametrize("mode", ["host", "join"])
def test_callbacks_are_given_to_the_client_before_it_connects(
    mode: str, sessions, config_path, monkeypatch
) -> None:
    server = host(sessions, config_path) if mode == "join" else None
    seen: list[tuple[Any, Any]] = []

    class Spy(CardyClient):
        def __init__(self, on_message=None, on_disconnect=None, **kwargs: Any) -> None:
            seen.append((on_message, on_disconnect))
            super().__init__(on_message, on_disconnect, **kwargs)

    monkeypatch.setattr(start_screen, "CardyClient", Spy)
    rec = Recorder()
    if mode == "host":
        host(sessions, config_path, **rec.kwargs())
    else:
        join(sessions, server, **rec.kwargs())
    assert seen == [(rec.on_message, rec.on_disconnect)], (
        "#129: pass the callbacks to CardyClient(on_message=..., on_disconnect=...)"
    )


def test_on_disconnect_is_called_once_when_server_stops(sessions, config_path) -> None:
    server = host(sessions, config_path)
    rec = Recorder()
    result = join(sessions, server, **rec.kwargs())
    assert rec.lobby.wait(TIMEOUT)
    server.server.stop()
    assert rec.disconnected.wait(TIMEOUT), "on_disconnect was not called"
    result.client.close()
    assert len(rec.reasons) == 1


@pytest.mark.parametrize("mode", ["host", "join"])
def test_on_disconnect_does_not_fire_on_local_close(
    mode: str, sessions, config_path
) -> None:
    rec = Recorder()
    if mode == "host":
        result = host(sessions, config_path, **rec.kwargs())
    else:
        result = join(sessions, host(sessions, config_path), **rec.kwargs())
    assert rec.lobby.wait(TIMEOUT)
    result.client.close()
    assert rec.reasons == []


def test_failing_callback_is_logged_and_ignored(sessions, config_path, caplog) -> None:
    called = threading.Event()

    def broken(_message: WireMessage) -> None:
        called.set()
        raise RuntimeError("callback boom")

    with caplog.at_level(logging.ERROR):
        result = host(sessions, config_path, on_message=broken)
        assert called.wait(TIMEOUT)
        next_lobby_update(result.client)
        join(sessions, result)
        next_lobby_update(result.client)
        result.client.close()
    assert "callback boom" in caplog.text


def test_run_web_app_is_not_exported_by_cardy_ui() -> None:
    import cardy.ui

    assert "run_web_app" not in cardy.ui.__all__


# --- the core without the web packages -----------------------------------

BLOCKED_RUN = """
import importlib, pkgutil, sys

BLOCKED = {"starlette", "uvicorn", "httpx", "websockets", "httptools", "uvloop",
           "watchfiles", "anyio", "yaml", "dotenv", "pytest_asyncio", "h11"}

class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError("blocked: " + name, name=name)

sys.meta_path.insert(0, Block())
import cardy

def walk(package):
    for info in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
        if info.name == "cardy.ui.web":
            continue
        module = importlib.import_module(info.name)
        if info.ispkg:
            walk(module)

walk(cardy)
from cardy.__main__ import main
sys.exit(main([], input_fn=lambda prompt="": "3", output_fn=lambda text="": None))
"""


def test_core_imports_and_runs_with_web_packages_blocked() -> None:
    done = subprocess.run(
        [sys.executable, "-c", BLOCKED_RUN],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr


# --- packaging and CI ----------------------------------------------------


def pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_core_dependencies_stay_empty() -> None:
    assert pyproject()["project"]["dependencies"] == []


@pytest.mark.parametrize(
    "extra,expected",
    [
        ("web", ["starlette>=0.37", "uvicorn[standard]>=0.29"]),
        ("web-dev", ["httpx>=0.27", "pytest-asyncio>=0.23"]),
    ],
)
def test_optional_dependencies(extra: str, expected: list[str]) -> None:
    extras = pyproject()["project"].get("optional-dependencies", {})
    assert extras.get(extra) == expected, f"#129: extra [{extra}] must be {expected}"


def test_static_files_are_package_data() -> None:
    data = pyproject().get("tool", {}).get("setuptools", {}).get("package-data", {})
    assert data.get("cardy") == ["ui/web/static/*", "ui/web/static/**/*"]


INSTALL_WEB = re.compile(r"pip install -e [\"']\.\[web,web-dev\][\"']")


def ci_jobs() -> dict[str, str]:
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    body = text.split("\njobs:", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", body)
    return dict(zip(parts[1::2], parts[2::2]))


def test_ci_test_job_installs_web_extras() -> None:
    assert INSTALL_WEB.search(ci_jobs()["test"]), '#129: install -e ".[web,web-dev]"'


def test_ci_has_core_only_job() -> None:
    jobs = ci_jobs()
    assert {"test", "core-only"} <= set(jobs), f"#129: jobs found: {sorted(jobs)}"
    job = jobs["core-only"]
    assert re.search(r"pip install -e [\"']?\.[\"']?(\s|$)", job), "install -e . only"
    assert "[web" not in job
    assert "dependencies" in job, "the job must assert dependencies == []"
    assert "cardy.__main__" in job, "the job must import cardy.__main__"


def test_cd_installs_web_extras_before_tests() -> None:
    text = (ROOT / ".github/workflows/cd.yml").read_text(encoding="utf-8")
    found = INSTALL_WEB.search(text)
    assert found, '#129: cd.yml must install -e ".[web,web-dev]"'
    assert found.start() < text.index("- name: Run tests")

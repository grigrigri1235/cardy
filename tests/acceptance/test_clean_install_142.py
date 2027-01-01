"""#142: the core runs without the web packages, both games play, nothing is left of games/.

The fresh environment is a new virtual environment without pip, made offline,
with only ``src`` on its path. No ``pip install`` runs here.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import venv
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ["sample.json", "president.json"]


# --- 142-1 ------------------------------------------------------------------


# Since #152 the audit has no allowlist: tests/unit/test_zero_leak_audit.py covers this.


# --- 142-2: a fresh environment without the web packages --------------------


@pytest.fixture(scope="module")
def fresh_python(tmp_path_factory: pytest.TempPathFactory) -> Path:
    home = tmp_path_factory.mktemp("fresh")
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(home)
    if os.name == "nt":
        return home / "Scripts" / "python.exe"
    return home / "bin" / "python"


def run(python: Path, cwd: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = os.environ | {"PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    return subprocess.run(
        [str(python), "-s", *args], cwd=cwd, env=env, input=stdin,
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


@pytest.mark.parametrize("package", ["starlette", "uvicorn", "httpx"])
def test_fresh_environment_has_no_web_package(
    fresh_python: Path, tmp_path: Path, package: str
) -> None:
    assert run(fresh_python, tmp_path, "-c", f"import {package}").returncode != 0


def test_console_starts_and_quits_without_extras(fresh_python: Path, tmp_path: Path) -> None:
    done = run(fresh_python, tmp_path, "-m", "cardy", "--ui", "console", stdin="3\n")
    assert done.returncode == 0, done.stdout + done.stderr


def test_web_without_extras_exits_2_with_the_install_hint(
    fresh_python: Path, tmp_path: Path
) -> None:
    done = run(fresh_python, tmp_path, "-m", "cardy", "--ui", "web", "--no-browser")
    assert done.returncode == 2, done.stdout + done.stderr
    assert 'pip install -e ".[web]"' in done.stdout + done.stderr


def test_project_has_no_core_dependencies() -> None:
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["dependencies"] == []


# --- 142-3: nothing is left of games/ ---------------------------------------


def test_games_folder_is_gone() -> None:
    folder = ROOT / "src" / "cardy" / "games"
    assert not folder.exists(), f"#142: delete {folder}, including stale __pycache__"


def test_git_clean_lists_nothing_from_games() -> None:
    done = subprocess.run(
        ["git", "clean", "-ndx"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr
    left = [line for line in done.stdout.splitlines() if "cardy/games" in line]
    assert not left, f"#142: leftovers of games/: {left}"


# --- 142-4: smoke run of both configs ---------------------------------------


@pytest.mark.parametrize("config_name", CONFIGS)
def test_console_pair_plays_the_config_to_the_end(tmp_path: Path, config_name: str) -> None:
    from tests.acceptance.test_issue_138_games import play

    _, _, game_over = play(tmp_path, config_name)
    assert game_over is not None and game_over["reason"] == "empty_hand", game_over


def read_until(socket: Any, *types: str) -> dict[str, Any]:
    while True:
        message = socket.receive_json()
        assert message["type"] not in ("ERROR", "LOCAL_DISCONNECT"), message
        if message["type"] in types:
            return message


def move(state: dict[str, Any]) -> dict[str, Any]:
    """The first thing the server says the active player may do."""
    choice = state["pending_choice"]
    if choice:
        payload = {"choice_id": choice["choice_id"], "value": choice["options"][0]["value"]}
        return {"action_type": "choose", "payload": payload}
    actions = state["you"]["available_actions"]
    for action in actions:
        if action["kind"] == "card_selection" and action["playable_card_ids"]:
            cards = action["playable_card_ids"][: max(action["min_cards"] or 0, 1)]
            return {"action_type": action["action_type"], "payload": {"card_ids": cards}}
    for action in actions:
        if action["kind"] == "simple":
            return {"action_type": action["action_type"], "payload": {}}
    raise AssertionError(f"the active player is offered nothing: {actions}")


def play_over_web(configs: Path, config_name: str) -> dict[str, Any]:
    from starlette.testclient import TestClient

    from cardy.engine.adapter import make_engine
    from cardy.ui.web.server import create_web_app
    from cardy.ui.web.session import WebSessionBridge
    from tests.integration.test_genericity_gate import check_schema
    from tests.integration.test_web_ui_bridge import SocketCalls

    token, port = "smoke-token", 8123  # TestClient opens no real port
    origin = f"http://127.0.0.1:{port}"
    headers = {"X-Cardy-Token": token, "Origin": origin}
    bridges = [WebSessionBridge(engine_factory=make_engine), WebSessionBridge()]
    calls = [
        SocketCalls(create_web_app(bridge, token=token, port=port, config_dir=configs))
        for bridge in bridges
    ]
    clients = [TestClient(app, base_url=origin) for app in calls]
    try:
        with clients[0] as host, clients[1] as guest:
            hosted = host.post(
                "/api/host",
                headers=headers,
                json={"config_path": f"{configs.name}/{config_name}", "username": "Alice"},
            )
            assert hosted.status_code == 200, hosted.text
            joined = guest.post(
                "/api/join",
                headers=headers,
                json={"host": "127.0.0.1", "port": hosted.json()["port"], "username": "Bob"},
            )
            assert joined.status_code == 200, joined.text
            url = f"/ws?token={token}"
            with calls[0].connect(host, url, {"Origin": origin}) as first:
                with calls[1].connect(guest, url, {"Origin": origin}) as second:
                    sockets = [first, second]
                    while len(read_until(first, "LOBBY_UPDATE")["payload"]["players"]) < 2:
                        pass
                    first.send_json({"type": "START_GAME", "payload": {}})
                    for _ in range(3000):
                        messages = [read_until(s, "STATE_UPDATE", "GAME_OVER") for s in sockets]
                        kinds = [m["type"] for m in messages]
                        assert kinds == ["STATE_UPDATE"] * 2, f"no last state: {kinds}"
                        states = [m["payload"] for m in messages]
                        if any(state["phase"] == "FINISHED" for state in states):
                            # The last state comes first, then the result.
                            for state in states:
                                assert state["phase"] == "FINISHED", state["phase"]
                                assert state["active_player_id"] is None
                                check_schema(state)
                            over = [s.receive_json() for s in sockets]
                            assert [m["type"] for m in over] == ["GAME_OVER"] * 2, over
                            assert over[1]["payload"] == over[0]["payload"]
                            return over[0]["payload"]
                        mover = next(
                            i for i, s in enumerate(states)
                            if s["you"]["available_actions"]
                            or (s["pending_choice"] or {}).get("options")
                        )
                        sockets[mover].send_json({"type": "ACTION", "payload": move(states[mover])})
                    raise AssertionError("the game does not end")
    finally:
        for bridge in bridges:
            bridge.disconnect()


@pytest.mark.parametrize("config_name", CONFIGS)
def test_two_web_bridges_play_the_config_to_the_end(tmp_path: Path, config_name: str) -> None:
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    data = json.loads((ROOT / "configs" / config_name).read_text(encoding="utf-8"))
    data["shuffle_seed"] = 7
    (tmp_path / config_name).write_text(json.dumps(data), encoding="utf-8")

    result: list[Any] = []

    def body() -> None:
        try:
            result.append(play_over_web(tmp_path, config_name))
        except BaseException as exc:
            result.append(exc)

    # A WebSocket read has no timeout of its own.
    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    thread.join(60.0)
    assert result, f"{config_name}: the web game hangs"
    if isinstance(result[0], BaseException):
        raise result[0]
    assert result[0]["reason"] == "empty_hand", result[0]

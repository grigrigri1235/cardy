"""``--ui web`` option of ``python -m cardy`` (#139, #150)."""

from __future__ import annotations

import sys
import types

import pytest

from cardy import __main__ as cli
from cardy.networking.shutdown import ShutdownMode


def factory(config):
    return None


@pytest.fixture
def web(monkeypatch):
    calls = []
    module = types.ModuleType("cardy.ui.web")

    def run_web_app(**kwargs):
        calls.append(kwargs)
        return 7

    module.run_web_app = run_web_app
    monkeypatch.setitem(sys.modules, "cardy.ui.web", module)
    return calls


@pytest.mark.parametrize("argv", [[], ["--ui", "console"]])
def test_console_is_the_default(monkeypatch, web, argv):
    ran = []

    def run_app(**kwargs):
        ran.append(kwargs)
        return types.SimpleNamespace(
            disconnected=False, game_over=None, quit_requested=True
        )

    monkeypatch.setattr(cli, "run_app", run_app)
    assert cli.main(argv, engine_factory=factory) == 0
    assert len(ran) == 1 and web == []


def test_web_dispatch(web):
    code = cli.main(
        ["--ui", "web", "--web-port", "8123", "--no-browser",
         "--bind-host", "h", "--bind-port", "5", "--join-host", "j"],
        engine_factory=factory,
        output_fn=print,
    )
    assert code == 7
    assert web == [
        {
            "engine_factory": factory,
            "shutdown_mode": ShutdownMode.CLOSE.value,
            "default_bind_host": "h",
            "default_bind_port": 5,
            "default_join_host": "j",
            "socket_timeout": 0.25,
            "connect_timeout": 5.0,
            "web_port": 8123,
            "open_browser": False,
            "output_fn": print,
        }
    ]


def test_missing_web_packages(monkeypatch):
    monkeypatch.setitem(sys.modules, "cardy.ui.web", None)
    lines = []
    code = cli.main(["--ui", "web"], engine_factory=factory, output_fn=lines.append)
    assert code == 2
    assert 'pip install -e ".[web]"' in "\n".join(lines)


def test_unknown_ui_value():
    with pytest.raises(SystemExit) as exc:
        cli.main(["--ui", "gui"])
    assert exc.value.code == 2

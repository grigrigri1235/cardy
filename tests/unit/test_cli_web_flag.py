"""Acceptance tests for the ``--ui web`` command line option (#150)."""

from __future__ import annotations

import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
import types
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import pytest

import cardy.__main__ as cli
import cardy.ui
from cardy.networking.shutdown import ShutdownMode

HINT = 'pip install -e ".[web]"'
URL_PREFIX = "Cardy web UI: "
TIMEOUT = 20.0


def _factory(*args, **kwargs):
    raise AssertionError("the engine must not be built by these tests")


def _main(argv, **kwargs):
    """Run ``cli.main``; return (exit code, output lines)."""
    lines: list[str] = []
    kwargs.setdefault("engine_factory", _factory)

    def no_input(prompt=""):
        raise AssertionError("no console input was expected")

    try:
        code = cli.main(
            argv,
            input_fn=no_input,
            output_fn=lambda *parts: lines.append(" ".join(map(str, parts))),
            **kwargs,
        )
    except SystemExit as exc:
        pytest.fail(f"main({argv}) should return an exit code, got SystemExit({exc.code})")
    return code, lines


@pytest.fixture
def web(monkeypatch):
    """Stand-in for ``cardy.ui.web`` that records calls to ``run_web_app``."""
    stand_in = types.ModuleType("cardy.ui.web")
    stand_in.calls = []
    stand_in.result = 0

    def run_web_app(
        *,
        engine_factory=None,
        shutdown_mode=ShutdownMode.CLOSE,
        default_bind_host="127.0.0.1",
        default_bind_port=0,
        default_join_host=None,
        socket_timeout=0.25,
        connect_timeout=5.0,
        web_port=0,
        open_browser=True,
        output_fn=print,
        config_dir=None,
    ):
        stand_in.calls.append(dict(locals()))
        return stand_in.result

    stand_in.run_web_app = run_web_app
    monkeypatch.setitem(sys.modules, "cardy.ui.web", stand_in)
    monkeypatch.setattr(cardy.ui, "web", stand_in, raising=False)
    return stand_in


@pytest.fixture
def console(monkeypatch):
    """Record calls to the console ``run_app`` instead of running it."""
    calls = []

    def run_app(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(disconnected=False, game_over=None, quit_requested=True)

    monkeypatch.setattr(cli, "run_app", run_app)
    return calls


def _only_call(web, console):
    assert console == [], "--ui web must not start the console app"
    assert len(web.calls) == 1, "--ui web should call cardy.ui.web.run_web_app once"
    return web.calls[0]


# --- default mode stays console -------------------------------------------


@pytest.mark.parametrize("argv", [[], ["--ui", "console"]], ids=["no-flag", "ui-console"])
def test_console_is_run_and_web_is_not_called(web, console, argv):
    code, _ = _main(argv)
    assert code == 0
    assert len(console) == 1, "console mode should call run_app once"
    assert web.calls == [], "console mode must not call run_web_app"


@pytest.mark.parametrize("argv", [[], ["--ui", "console"]], ids=["no-flag", "ui-console"])
def test_console_mode_does_not_import_the_web_package(argv):
    script = (
        "import sys, types\n"
        "import cardy.__main__ as cli\n"
        "cli.run_app = lambda **kw: types.SimpleNamespace("
        "disconnected=False, game_over=None, quit_requested=True)\n"
        "code = cli.main(sys.argv[1:])\n"
        "bad = [m for m in ('cardy.ui.web', 'starlette', 'uvicorn') if m in sys.modules]\n"
        "assert not bad, f'console mode must not import {bad}'\n"
        "raise SystemExit(code)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, *argv],
        capture_output=True, text=True, timeout=TIMEOUT,
    )
    assert done.returncode == 0, f"console mode should exit 0: {done.stderr}"


# --- --ui web dispatch ------------------------------------------------------


def test_web_port_and_no_browser_are_passed_and_result_is_the_exit_code(web, console):
    web.result = 7
    code, _ = _main(["--ui", "web", "--web-port", "8123", "--no-browser"])
    call = _only_call(web, console)
    assert call["web_port"] == 8123, "expected run_web_app(web_port=8123)"
    assert call["open_browser"] is False, "--no-browser should give open_browser=False"
    assert code == 7, "main should return what run_web_app returns"


def test_web_defaults_are_any_free_port_and_open_browser(web, console):
    code, _ = _main(["--ui", "web"])
    call = _only_call(web, console)
    assert code == 0
    assert call["web_port"] == 0, "--web-port should default to 0"
    assert call["open_browser"] is True, "the browser should open unless --no-browser"
    assert call["engine_factory"] is _factory
    assert ShutdownMode(call["shutdown_mode"]) is ShutdownMode.CLOSE
    assert call["default_bind_host"] == "127.0.0.1"
    assert call["default_bind_port"] == 0
    assert call["default_join_host"] is None
    assert call["socket_timeout"] == 0.25
    assert call["connect_timeout"] == 5.0


def test_web_mode_passes_on_the_network_flags(web, console):
    other = next(mode for mode in ShutdownMode if mode is not ShutdownMode.CLOSE)
    lines: list[str] = []
    output = lines.append
    code = cli.main(
        [
            "--ui", "web", "--shutdown-mode", other.value,
            "--socket-timeout", "0.5", "--connect-timeout", "9",
            "--bind-host", "0.0.0.0", "--bind-port", "4567",
            "--join-host", "example.invalid",
            "--poll-timeout", "1", "--receive-timeout", "2",
        ],
        output_fn=output,
        engine_factory=_factory,
    )
    call = _only_call(web, console)
    assert code == 0
    assert ShutdownMode(call["shutdown_mode"]) is other
    assert call["socket_timeout"] == 0.5
    assert call["connect_timeout"] == 9.0
    assert call["default_bind_host"] == "0.0.0.0", "--bind-host is a default for the page"
    assert call["default_bind_port"] == 4567
    assert call["default_join_host"] == "example.invalid"
    assert call["output_fn"] is output, "run_web_app should print through output_fn"


def test_web_mode_resolves_the_default_engine_factory(web, console, monkeypatch):
    from cardy.engine.adapter import make_engine

    monkeypatch.delenv("CARDY_ENGINE_FACTORY", raising=False)
    code, _ = _main(["--ui", "web", "--no-browser"], engine_factory=None)
    assert code == 0
    assert _only_call(web, console)["engine_factory"] is make_engine


@pytest.mark.parametrize(
    "argv, expected",
    [
        (["--ui", "gui"], "argument --ui: invalid choice"),
        (["--ui", "web", "--web-port", "abc"], "argument --web-port"),
    ],
    ids=["unknown-ui", "non-integer-port"],
)
def test_bad_flag_value_is_an_argparse_error_with_code_2(web, console, capsys, argv, expected):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv, output_fn=lambda line: None, engine_factory=_factory)
    assert exc.value.code == 2
    assert expected in capsys.readouterr().err
    assert web.calls == [] and console == []


# --- missing web packages ---------------------------------------------------


def _assert_hint(console):
    code, lines = _main(["--ui", "web", "--no-browser"])
    assert code == 2, "missing web packages should exit with code 2"
    assert HINT in "\n".join(lines), f"output_fn should get a message with {HINT}"
    assert console == [], "must not fall back to the console app"


def test_unimportable_web_package_prints_install_hint_and_exits_2(console, monkeypatch):
    monkeypatch.setitem(sys.modules, "cardy.ui.web", None)
    monkeypatch.delattr(cardy.ui, "web", raising=False)
    _assert_hint(console)


@pytest.mark.parametrize("missing", ["starlette", "uvicorn"])
def test_missing_third_party_package_prints_install_hint_and_exits_2(
    console, monkeypatch, missing
):
    """The real ``cardy.ui.web`` is imported with one of its packages hidden."""
    saved = dict(sys.modules)
    had_web = "web" in vars(cardy.ui)
    old_web = vars(cardy.ui).get("web")
    try:
        for name in list(sys.modules):
            if name.split(".")[0] == missing or name.startswith("cardy.ui.web"):
                del sys.modules[name]
        sys.modules[missing] = None
        if had_web:
            del cardy.ui.web
        _assert_hint(console)
    finally:
        # Put every touched module back so later tests see the same objects.
        for name in list(sys.modules):
            if name == missing or name.startswith((missing + ".", "cardy.ui.web")):
                del sys.modules[name]
        sys.modules.update(
            {
                name: module
                for name, module in saved.items()
                if name.split(".")[0] == missing or name.startswith("cardy.ui.web")
            }
        )
        if had_web:
            cardy.ui.web = old_web
        else:
            vars(cardy.ui).pop("web", None)


# --- the real server: address, ports, exit codes, browser -------------------


@pytest.fixture
def browser(tmp_path):
    """A fake ``BROWSER`` that reports each opened address to a local socket."""
    listener = socket.create_server(("127.0.0.1", 0))
    script = tmp_path / "fake_browser.py"
    script.write_text(
        "import socket, sys\n"
        f"with socket.create_connection(('127.0.0.1', {listener.getsockname()[1]})) as s:\n"
        "    s.sendall(sys.argv[1].encode())\n",
        encoding="utf-8",
    )
    command = f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" %s'

    def opened(timeout):
        listener.settimeout(timeout)
        try:
            connection, _ = listener.accept()
        except (TimeoutError, BlockingIOError):
            return None
        with connection:
            connection.settimeout(TIMEOUT)
            return connection.makefile("rb").read().decode()

    with listener:
        yield types.SimpleNamespace(command=command, opened=opened)


def _env(browser):
    env = dict(os.environ, PYTHONUNBUFFERED="1", BROWSER=browser.command)
    env.pop("CARDY_ENGINE_FACTORY", None)
    return env


@pytest.fixture
def launch(tmp_path, browser):
    """Start ``python -m cardy --ui web``; always kill it when the test ends."""
    pytest.importorskip("starlette")
    pytest.importorskip("uvicorn")
    processes = []

    def start(*flags):
        process = subprocess.Popen(
            [sys.executable, "-m", "cardy", "--ui", "web", *flags],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=tmp_path, env=_env(browser),
            # A background test run may leave SIGINT ignored; restore Ctrl+C.
            preexec_fn=None if os.name == "nt"
            else lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        processes.append(process)
        found: queue.Queue = queue.Queue()

        def read():
            seen = []
            for line in process.stdout:
                seen.append(line)
                if line.startswith(URL_PREFIX):
                    found.put((line[len(URL_PREFIX):].strip(), seen))
            found.put((None, seen))

        threading.Thread(target=read, daemon=True).start()
        try:
            url, seen = found.get(timeout=TIMEOUT)
        except queue.Empty:
            pytest.fail(f"expected a line starting {URL_PREFIX!r} on output")
        if url is None:
            process.wait(timeout=TIMEOUT)
            pytest.fail(
                f"expected {URL_PREFIX!r}<address>; exited {process.returncode}; "
                f"stdout={''.join(seen)!r} stderr={process.stderr.read()!r}"
            )
        return process, url

    yield start
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=TIMEOUT)


def _request(request):
    """Send a request, retrying while the server is still starting."""
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + TIMEOUT
    while True:
        try:
            with opener.open(request, timeout=TIMEOUT) as response:
                return response.status
        except URLError as exc:
            refused = isinstance(exc.reason, ConnectionRefusedError)
            if not refused or time.monotonic() > deadline:
                raise
            threading.Event().wait(0.05)


def _shut_down(process, url):
    """Shut down the way the page does and return the exit code."""
    parts = urlsplit(url)
    token = parse_qs(parts.query)["token"][0]
    origin = f"http://{parts.netloc}"
    status = _request(
        Request(
            f"{origin}/api/shutdown", data=b"", method="POST",
            headers={"X-Cardy-Token": token, "Origin": origin},
        )
    )
    assert status == 202
    return process.wait(timeout=TIMEOUT)


def _free_port():
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return probe.getsockname()[1]


def test_server_listens_on_localhost_only_even_with_bind_host(launch):
    process, url = launch("--no-browser", "--bind-host", "0.0.0.0")
    parts = urlsplit(url)
    assert (parts.scheme, parts.hostname, parts.path) == ("http", "127.0.0.1", "/")
    assert parts.port, "the printed address should hold the real port, not 0"
    assert parse_qs(parts.query).get("token"), "the address should carry a token"
    assert _request(url) == 200, "the printed address should serve the page"
    with pytest.raises(OSError):
        # Another loopback address is reachable only if bound more widely.
        socket.create_connection(("127.0.0.2", parts.port), timeout=2).close()


def test_web_port_flag_sets_the_port_and_page_shutdown_exits_0(launch, browser):
    port = _free_port()
    process, url = launch("--no-browser", "--web-port", str(port))
    assert urlsplit(url).port == port, "--web-port should set the listening port"
    assert _request(url) == 200
    assert _shut_down(process, url) == 0, "page shutdown should exit with code 0"
    assert browser.opened(0) is None, "--no-browser must not open a browser"


def test_browser_is_opened_at_the_printed_address_by_default(launch, browser):
    process, url = launch()
    assert browser.opened(TIMEOUT) == url, "the printed address should be opened"


@pytest.mark.skipif(os.name == "nt", reason="cannot send Ctrl+C to one child on Windows")
def test_ctrl_c_exits_0(launch):
    process, url = launch("--no-browser")
    assert _request(url) == 200
    process.send_signal(signal.SIGINT)
    assert process.wait(timeout=TIMEOUT) == 0, "Ctrl+C should exit with code 0"


def _run_to_exit(port, tmp_path, browser):
    pytest.importorskip("starlette")
    pytest.importorskip("uvicorn")
    try:
        return subprocess.run(
            [sys.executable, "-m", "cardy", "--ui", "web", "--no-browser",
             "--web-port", str(port)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL,
            cwd=tmp_path, env=_env(browser), timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"--web-port {port} should exit with code 2, but kept running")


def _assert_port_error(done):
    assert done.returncode == 2, f"expected exit code 2: {done.stdout}{done.stderr}"
    assert any(line.startswith("Error:") for line in done.stdout.splitlines()), (
        f"expected a line starting 'Error:'; stdout={done.stdout!r} stderr={done.stderr!r}"
    )


@pytest.mark.parametrize("port", [-1, 65536])
def test_port_number_out_of_range_exits_2_with_error(port, tmp_path, browser):
    _assert_port_error(_run_to_exit(port, tmp_path, browser))


def test_port_in_use_exits_2_with_error(tmp_path, browser):
    with socket.socket() as holder:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        _assert_port_error(_run_to_exit(holder.getsockname()[1], tmp_path, browser))

"""Local web server for the browser UI (#139).

It listens on 127.0.0.1 only. Importing this module needs the ``web`` extra.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from http import HTTPStatus
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import threading
from typing import Any
import webbrowser

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
import uvicorn

from cardy.contracts.config import GameConfig
from cardy.networking.shutdown import ShutdownMode
from cardy.ui.start_screen import EngineFactory
from cardy.ui.web.session import BridgeError, WebSessionBridge

HOST = "127.0.0.1"
STATIC_DIR = Path(__file__).resolve().parent / "static"
# Largest request body that is read.
MAX_MESSAGE_BYTES = 64 * 1024
# Hard limit for a browser message; above it the socket closes. It is far above
# the TCP frame limit, so a message that is merely too big gets an ERROR.
MAX_WS_MESSAGE_BYTES = 1024 * 1024
# Set explicitly: some systems map .js to a type that browsers refuse.
_MEDIA_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


class _RequestError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _bad_request(message: str) -> _RequestError:
    return _RequestError(400, "INVALID_REQUEST", message)


async def _error_response(request: Request, exc: _RequestError) -> Response:
    return JSONResponse(
        {"code": exc.code, "message": exc.message}, status_code=exc.status
    )


async def _http_error_response(request: Request, exc: HTTPException) -> Response:
    """Give Starlette's own errors, like an unknown route, the same shape."""
    return JSONResponse(
        {"code": HTTPStatus(exc.status_code).name, "message": exc.detail},
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def _crash_response(request: Request, exc: Exception) -> Response:
    return JSONResponse(
        {"code": "INTERNAL_ERROR", "message": "Internal server error."},
        status_code=500,
    )


def _static_files() -> dict[str, Path]:
    """Map each servable name to its file, by listing ``STATIC_DIR``.

    Names are relative, with forward slashes. A link that leads outside the
    folder is left out.
    """
    root = STATIC_DIR.resolve()
    files = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = Path(folder, name)
            if path.resolve().is_relative_to(root) and path.is_file():
                files[path.relative_to(root).as_posix()] = path
    return files


def _read_static(name: str) -> Response:
    """Serve a file from ``STATIC_DIR``, and nothing outside it."""
    # The request text is only compared with listed names. Joining it to a path
    # would let a Windows network path make the machine contact another one.
    try:
        target = _static_files().get(name)
    except (OSError, ValueError):
        target = None
    if target is None:
        raise _RequestError(404, "NOT_FOUND", "File not found.")
    media_type = _MEDIA_TYPES.get(target.suffix) or mimetypes.guess_type(target.name)[0]
    return Response(
        target.read_bytes(), media_type=media_type or "application/octet-stream"
    )


async def _static_file(path: str) -> Response:
    # Starlette's FileResponse would leave an extra worker thread running.
    return await asyncio.to_thread(_read_static, path)


def _default_config_dir() -> Path | None:
    for folder in (Path.cwd() / "configs", Path(__file__).resolve().parents[4] / "configs"):
        if folder.is_dir():
            return folder
    return None


def _list_configs(folder: Path | None) -> dict[str, tuple[Path, GameConfig]]:
    """Return the loadable ``*.json`` configs in *folder*, sorted by file name.

    Each key is the path a browser sees and sends back: ``folder/file.json``.
    """
    configs = {}
    if folder is None:
        return configs
    folder_name = Path(os.path.abspath(folder)).name
    for path in sorted(folder.glob("*.json")):
        try:
            config = GameConfig.from_json_file(path)
        except Exception:  # a file that does not load is not offered
            continue
        configs[f"{folder_name}/{path.name}"] = (path, config)
    return configs


async def _json_body(request: Request) -> dict[str, Any]:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_MESSAGE_BYTES:
            raise _bad_request("Request body is too large.")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise _bad_request("Request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise _bad_request("Request body must be a JSON object.")
    return data


def _field(data: dict[str, Any], name: str, kind: type, default: Any = None) -> Any:
    value = data.get(name)
    if value is None:
        value = default
    if type(value) is not kind:  # bool must not pass as int
        raise _bad_request(f"'{name}' is missing or has the wrong type.")
    return value


def _port_field(
    data: dict[str, Any], name: str, lowest: int, default: int | None = None
) -> int:
    port = _field(data, name, int, default)
    if not lowest <= port <= 65535:
        raise _bad_request(f"'{name}' must be {lowest}-65535.")
    return port


class _Shutdown:
    """Ends the server after a grace time, unless a browser comes back."""

    def __init__(
        self,
        bridge: WebSessionBridge,
        on_shutdown: Callable[[], None] | None,
        grace_seconds: float,
    ) -> None:
        self._bridge = bridge
        self._on_shutdown = on_shutdown
        self.grace_seconds = grace_seconds
        self.browsers = 0
        self.timer: asyncio.Task | None = None
        self._done = False

    def start(self) -> None:
        self.cancel()
        self.timer = asyncio.get_running_loop().create_task(self._run())

    def cancel(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    async def _run(self) -> None:
        await asyncio.sleep(self.grace_seconds)
        if self.browsers or self._done:
            return
        await asyncio.to_thread(self._bridge.disconnect)
        self._done = True
        if self._on_shutdown is not None:
            self._on_shutdown()


def create_web_app(
    bridge: WebSessionBridge,
    *,
    token: str,
    port: int,
    config_dir: str | Path | None = None,
    on_shutdown: Callable[[], None] | None = None,
    grace_seconds: float = 2.5,
    default_bind_host: str = HOST,
    default_bind_port: int = 0,
    default_join_host: str | None = None,
) -> Starlette:
    """Build the web application around *bridge*."""
    folder = Path(config_dir) if config_dir is not None else _default_config_dir()
    origins = {f"http://{HOST}:{port}", f"http://localhost:{port}"}
    shutdown = _Shutdown(bridge, on_shutdown, grace_seconds)

    def token_ok(conn: HTTPConnection) -> bool:
        sent = conn.headers.get("x-cardy-token")
        if sent is None:
            sent = conn.query_params.get("token", "")
        return secrets.compare_digest(sent.encode(), token.encode())

    def origin_ok(conn: HTTPConnection, *, required: bool) -> bool:
        origin = conn.headers.get("origin")
        return not required if origin is None else origin in origins

    def check(request: Request, *, need_token: bool = True) -> None:
        if need_token and not token_ok(request):
            raise _RequestError(401, "UNAUTHORIZED", "Missing or wrong token.")
        if not origin_ok(request, required=request.method == "POST"):
            raise _RequestError(403, "FORBIDDEN_ORIGIN", "Origin is not allowed.")

    async def index(request: Request) -> Response:
        check(request, need_token=False)
        return await _static_file("index.html")

    async def static(request: Request) -> Response:
        check(request, need_token=False)
        return await _static_file(request.path_params["path"])

    async def configs(request: Request) -> Response:
        check(request)
        found = await asyncio.to_thread(_list_configs, folder)
        return JSONResponse(
            {
                "configs": [
                    {
                        "path": listed,
                        "game_name": config.game_name,
                        "min_players": config.min_players,
                        "max_players": config.max_players,
                        "deck_size": config.deck_size,
                        "initial_hand_size": config.initial_hand_size,
                    }
                    for listed, (_, config) in found.items()
                ],
                "defaults": {
                    "bind_host": default_bind_host,
                    "bind_port": default_bind_port,
                    "join_host": default_join_host,
                },
            }
        )

    async def open_session(
        call: Callable[..., dict], *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        """Run a host or join call. Return its session info without ``connected``."""
        try:
            info = await asyncio.to_thread(call, *args, **kwargs)
        except BridgeError as exc:
            raise _RequestError(400, exc.code, exc.message) from exc
        return {key: value for key, value in info.items() if key != "connected"}

    async def host(request: Request) -> Response:
        check(request)
        data = await _json_body(request)
        listed = _field(data, "config_path", str)
        username = _field(data, "username", str)
        bind_host = _field(data, "bind_host", str, default_bind_host)
        bind_port = _port_field(data, "bind_port", 0, default_bind_port)
        # Only a listed name is accepted, so the browser cannot choose a path.
        found = await asyncio.to_thread(_list_configs, folder)
        if listed not in found:
            raise _RequestError(400, "UNKNOWN_CONFIG", "Unknown config.")
        info = await open_session(
            bridge.host, found[listed][0], username,
            bind_host=bind_host, bind_port=bind_port,
        )
        return JSONResponse(info)

    async def join(request: Request) -> Response:
        check(request)
        data = await _json_body(request)
        info = await open_session(
            bridge.join,
            _field(data, "host", str),
            _port_field(data, "port", 1),
            _field(data, "username", str),
        )
        info.pop("game_name", None)  # only the host's answer names the game
        return JSONResponse(info)

    async def disconnect(request: Request) -> Response:
        check(request)
        await asyncio.to_thread(bridge.disconnect)
        return JSONResponse({"ok": True})

    async def request_shutdown(request: Request) -> Response:
        check(request)
        shutdown.start()
        return JSONResponse({"scheduled": True}, status_code=202)

    async def websocket(ws: WebSocket) -> None:
        # Accept first, so the browser can see the close code.
        await ws.accept()
        if not token_ok(ws):
            await ws.close(4401)
            return
        if not origin_ok(ws, required=True):
            await ws.close(4403)
            return

        queue: asyncio.Queue = asyncio.Queue()
        shutdown.browsers += 1
        shutdown.cancel()

        async def send() -> None:
            while True:
                await ws.send_text(json.dumps(await queue.get()))

        async def receive() -> None:
            while True:
                event = await ws.receive()
                if event["type"] == "websocket.disconnect":
                    return
                text = event.get("text")
                data = text if text is not None else event.get("bytes") or b""
                if len(data) > MAX_WS_MESSAGE_BYTES:
                    await ws.close(1009)
                    return
                message = None  # the bridge answers this with an error
                if text is not None:
                    with contextlib.suppress(ValueError, RecursionError):
                        message = json.loads(text)
                error = await asyncio.to_thread(bridge.send, message)
                if error is not None:
                    queue.put_nowait(error)

        tasks: list[asyncio.Task] = []
        try:
            bridge.subscribe(asyncio.get_running_loop(), queue)
            tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                # A browser that went away is a normal end.
                with contextlib.suppress(WebSocketDisconnect, RuntimeError, OSError):
                    task.result()
        finally:
            shutdown.browsers -= 1
            bridge.unsubscribe(queue)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        try:
            yield
        finally:
            shutdown.cancel()

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/static/{path:path}", static),
            Route("/api/configs", configs),
            Route("/api/host", host, methods=["POST"]),
            Route("/api/join", join, methods=["POST"]),
            Route("/api/disconnect", disconnect, methods=["POST"]),
            Route("/api/shutdown", request_shutdown, methods=["POST"]),
            WebSocketRoute("/ws", websocket),
        ],
        exception_handlers={
            _RequestError: _error_response,
            HTTPException: _http_error_response,
            Exception: _crash_response,
        },
        lifespan=lifespan,
    )
    app.state.shutdown = shutdown
    return app


def _listen(port: int) -> socket.socket:
    """Return a socket listening on the local address, or raise ``OSError``."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":  # on Windows this would allow a port already in use
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen()
    except OSError:
        sock.close()
        raise
    return sock


def run_web_app(
    *,
    engine_factory: EngineFactory | None = None,
    shutdown_mode: ShutdownMode | str = ShutdownMode.CLOSE,
    default_bind_host: str = HOST,
    default_bind_port: int = 0,
    default_join_host: str | None = None,
    socket_timeout: float = 0.25,
    connect_timeout: float = 5.0,
    web_port: int = 0,
    open_browser: bool = True,
    output_fn: Callable[[str], Any] = print,
    config_dir: str | Path | None = None,
) -> int:
    """Serve the browser UI until the page or Ctrl+C ends it. Return an exit code."""
    if not 0 <= web_port <= 65535:
        output_fn(f"Error: web port must be 0-65535, got {web_port}.")
        return 2
    try:
        sock = _listen(web_port)
    except OSError as exc:
        output_fn(f"Error: cannot listen on {HOST}:{web_port}: {exc}")
        return 2

    bridge = WebSessionBridge(
        engine_factory=engine_factory,
        shutdown_mode=shutdown_mode,
        socket_timeout=socket_timeout,
        connect_timeout=connect_timeout,
    )
    try:
        with sock:
            port = sock.getsockname()[1]
            token = secrets.token_urlsafe(24)

            def stop() -> None:
                server.should_exit = True

            app = create_web_app(
                bridge,
                token=token,
                port=port,
                config_dir=config_dir,
                on_shutdown=stop,
                default_bind_host=default_bind_host,
                default_bind_port=default_bind_port,
                default_join_host=default_join_host,
            )
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    log_level="warning",
                    access_log=False,  # request lines carry the token
                    ws_max_size=MAX_WS_MESSAGE_BYTES,
                    timeout_graceful_shutdown=2,
                )
            )
            url = f"http://{HOST}:{port}/?token={token}"
            output_fn(f"Cardy web UI: {url}")
            if open_browser:
                # A text-mode browser blocks until closed; the server must still start.
                opener = threading.Thread(
                    target=webbrowser.open, args=(url,), daemon=True
                )
                opener.start()
                opener.join(timeout=1.0)
            server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    finally:
        bridge.disconnect()
    return 0


__all__ = ["create_web_app", "run_web_app"]

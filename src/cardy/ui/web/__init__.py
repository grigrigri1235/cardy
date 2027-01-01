"""Web UI for cardy (#139).

``run_web_app`` is loaded on first use, so the session bridge can be imported
without the ``web`` extra. Importing it without the extra raises ``ImportError``.
"""

from typing import Any

from cardy.ui.web.session import BridgeError, WebSessionBridge

__all__ = ["BridgeError", "WebSessionBridge", "run_web_app"]


def __getattr__(name: str) -> Any:
    if name == "run_web_app":
        from cardy.ui.web.server import run_web_app

        return run_web_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

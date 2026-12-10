"""Native pywebview desktop shell hosting the in-process FastAPI server."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import uvicorn

from papers_studio.api.app import create_app
from papers_studio.config.manager import ConfigManager


def _find_free_port(host: str, preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex((host, preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def launch_desktop_app(config_manager: ConfigManager | None = None) -> None:
    """Start the in-process FastAPI server and open the pywebview native window."""
    import webview

    cfg_mgr = config_manager or ConfigManager()
    host = cfg_mgr.config.server.host
    port = _find_free_port(host, cfg_mgr.config.server.port)
    app = create_app(cfg_mgr)

    server_config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(server_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    health_url = f"http://{host}:{port}/health"
    for _ in range(50):
        try:
            r = httpx.get(health_url, timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    webview.create_window(
        "PapersStudio",
        url=f"http://{host}:{port}/",
        width=1180,
        height=820,
        min_size=(860, 600),
        text_select=True,
    )
    try:
        webview.start()
    finally:
        server.should_exit = True

"""Uvicorn runner that binds only the loopback interface.

CLI usage::

    from takefork.api.runner import run_server

    run_server(service, port=0, on_ready=lambda url: print(url))

``port=0`` picks an available port; the actual port is passed into
``create_app`` before serving so Host/Origin checks pin the real authority.
The session token is never printed or placed in a URL.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from takefork.api.server import create_app
from takefork.service import TakeForkService

_READY_TIMEOUT = 0.25


class LoopbackServer:
    """A pre-bound loopback socket + configured uvicorn server."""

    def __init__(
        self,
        service: TakeForkService | None = None,
        *,
        data_dir: Path | None = None,
        sample_dir: Path | None = None,
        review_web_dir: Path | None = None,
        port: int = 0,
        host: str = "127.0.0.1",
        session_token: str | None = None,
        log_level: str = "warning",
    ) -> None:
        bind_host = "127.0.0.1" if host == "localhost" else host
        if bind_host != "127.0.0.1":
            raise ValueError("TakeFork only binds the local API to 127.0.0.1")
        if not isinstance(port, int) or not (0 <= port <= 65535):
            raise ValueError("port must be an integer between 0 and 65535")

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind_host, port))
            sock.listen(128)
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        try:
            actual_port = int(sock.getsockname()[1])
            self.app: FastAPI = create_app(
                service,
                data_dir=data_dir,
                sample_dir=sample_dir,
                review_web_dir=review_web_dir,
                port=actual_port,
                host=bind_host,
                session_token=session_token,
            )
        except Exception:
            sock.close()
            raise
        self._sock = sock
        self.host = bind_host
        self.port = actual_port
        self.config = uvicorn.Config(
            self.app,
            host=bind_host,
            port=actual_port,
            log_level=log_level,
            access_log=False,
            lifespan="off",
        )
        self.server = uvicorn.Server(self.config)
        self._closed = False

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def run(self) -> None:
        """Block serving HTTP on the loopback socket until shutdown."""
        self.server.run(sockets=[self._sock])

    def shutdown(self) -> None:
        self.server.should_exit = True

    def close(self) -> None:
        self.shutdown()
        if not self._closed:
            self._closed = True
            try:
                self._sock.close()
            except OSError:
                pass


def run_server(
    service: TakeForkService | None = None,
    *,
    data_dir: Path | None = None,
    sample_dir: Path | None = None,
    review_web_dir: Path | None = None,
    port: int = 0,
    host: str = "127.0.0.1",
    session_token: str | None = None,
    on_ready: Callable[[str], None] | None = None,
) -> None:
    """Bind loopback, call ``on_ready(url)`` and serve until interrupted.

    ``url`` never contains a session token; the token is delivered only via
    the HttpOnly cookie and the injected ``<meta>`` tag in the HTML shell.
    """
    srv = LoopbackServer(
        service,
        data_dir=data_dir,
        sample_dir=sample_dir,
        review_web_dir=review_web_dir,
        port=port,
        host=host,
        session_token=session_token,
    )
    if on_ready is not None:
        on_ready(srv.url)
    try:
        srv.run()
    finally:
        srv.close()


serve = run_server

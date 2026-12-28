"""Runs the website inside the existing event loop. It listens on this computer only."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import sys
from typing import Iterator, Optional

import uvicorn

from ..config import Settings
from ..db import Database
from ..service import Service
from .app import create_app

log = logging.getLogger(__name__)
HOST = "127.0.0.1"


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Ctrl+C belongs to the application, not to the web server."""
        yield


class WebServer:
    def __init__(self, db: Database, settings: Settings, service: Optional[Service] = None) -> None:
        self.db = db
        self.port = settings.web_port
        self.url = f"http://localhost:{self.port}"
        config = uvicorn.Config(create_app(db, settings, service), log_config=None, access_log=False, lifespan="off",
                                server_header=False, proxy_headers=False, timeout_graceful_shutdown=3)
        self._server = _Server(config)
        self._task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        """Raises OSError when the port is taken."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((HOST, self.port))
        except OSError:
            sock.close()
            raise
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]))
        log.info("Website: %s", self.url)

    async def wait(self) -> None:
        if self._task:
            await asyncio.shield(self._task)

    async def stop(self) -> None:
        self._server.should_exit = True
        if self._task:
            with contextlib.suppress(Exception):
                await self._task

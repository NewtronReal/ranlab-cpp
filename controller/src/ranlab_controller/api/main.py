"""Wiring the API to the real Docker and netd (``ranlab serve``)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from .. import __version__
from ..netd import NetdClient, NetdError, NetdUnavailable
from ..runtime import DockerRuntime, RuntimeError_
from ..runtime.init import find_init_binary
from ..store import Database, EventLog, SqliteLabStore, default_db_path
from .app import create_app
from .events import EventBus
from .service import LabService


def build_app(netd_socket: str | None = None, db_path: str | None = None) -> FastAPI:
    def runtime() -> DockerRuntime:
        return DockerRuntime()

    def netd() -> NetdClient:
        return NetdClient(netd_socket)

    def health() -> dict[str, Any]:
        out: dict[str, Any] = {"status": "ok", "version": __version__}
        try:
            DockerRuntime()
            out["docker"] = "ok"
        except RuntimeError_ as e:
            out["docker"] = str(e)
            out["status"] = "degraded"
        try:
            with NetdClient(netd_socket, timeout=2) as c:
                out["netd_capabilities"] = c.hello()["capabilities"]
            out["netd"] = "ok"
        except (NetdUnavailable, NetdError) as e:
            out["netd"] = str(e)
            out["status"] = "degraded"
        return out

    db = Database(db_path or default_db_path())
    bus = EventBus(EventLog(db))
    service = LabService(SqliteLabStore(db), runtime, netd, find_init_binary(), events=bus)
    for name in service.recover():
        print(f"ranlab-api: lab {name!r} was interrupted by a restart; marked failed")
    return create_app(service, health=health, bus=bus)

"""Wiring the API to the real Docker and netd (``ranlab serve``)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from .. import __version__
from ..agenthub import AgentHub
from ..netd import NetdClient, NetdError, NetdUnavailable
from ..packages.images import PackageResolver
from ..packages.store import PackageStore, default_package_dir
from ..portstats import PortStatsPoller
from ..runtime import DockerRuntime, RuntimeError_
from ..runtime.init import find_init_binary
from ..store import Database, EventLog, SqliteLabStore, default_db_path
from .app import create_app
from .events import EventBus
from .service import LabService


def mount_ui(app: FastAPI, web_dir: str | Path) -> None:
    """Serve the built web UI (web/dist) at ``/``, beside the API on the same
    origin: no proxy, no CORS. Mounted last, so every API route matches first;
    the UI routes with the URL hash, so ``/`` is its only page."""
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=web_dir, html=True), name="ui")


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

    path = Path(db_path) if db_path else default_db_path()
    db = Database(path)
    bus = EventBus(EventLog(db))
    packages = PackageStore(db, default_package_dir(path))
    hub = AgentHub(bus)
    service = LabService(
        SqliteLabStore(db),
        runtime,
        netd,
        find_init_binary(),
        events=bus,
        packages=PackageResolver(packages),
        agents=hub,
    )
    for name in service.recover():
        print(f"ranlab-api: lab {name!r} was interrupted by a restart; marked failed")
    ports = PortStatsPoller(netd, bus)
    app = create_app(service, health=health, bus=bus, packages=packages, agents=hub, ports=ports)
    app.router.on_startup.append(lambda: _start_hub(hub, service))
    app.router.on_startup.append(ports.start)
    app.router.on_shutdown.append(ports.stop)
    app.router.on_shutdown.append(hub.stop)
    if web_dir := os.environ.get("RANLAB_WEB_DIR"):  # set in the container image
        mount_ui(app, web_dir)
    return app


def _start_hub(hub: AgentHub, service: LabService) -> None:
    """Starts the hub and reopens the sockets of labs that are still deployed, so
    their nodes can reconnect after an API restart (the SDK retries)."""
    from ..state import LabStatus

    hub.start()
    for stored in service.list():
        if stored.status == LabStatus.DEPLOYED:
            for node in stored.lab.nodes:
                level = node.logging.level if node.logging else "info"
                hub.open_node(stored.lab.name, node.name, level)
            # Acks are kept in memory only: after a restart, routes start from now.
            hub.set_routes(stored.lab.name, stored.lab.streams)

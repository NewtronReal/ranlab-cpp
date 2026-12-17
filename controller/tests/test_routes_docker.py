"""The Phase 21b gate on real containers: the dummy SMO prints the dummy O-RU's
warn+ logs, routed by examples/labs/smo-alarms.json. Skipped without Docker."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from fakes import FakeNetd  # noqa: E402
from ranlab_controller import reconcile  # noqa: E402
from ranlab_controller.agenthub import AgentHub  # noqa: E402
from ranlab_controller.api.events import EventBus  # noqa: E402
from ranlab_controller.lab import load  # noqa: E402
from ranlab_controller.packages.build import build_package  # noqa: E402
from ranlab_controller.packages.images import PackageResolver, image_tag  # noqa: E402
from ranlab_controller.packages.store import PackageStore  # noqa: E402
from ranlab_controller.runtime import DockerRuntime  # noqa: E402
from ranlab_controller.runtime.init import find_init_binary  # noqa: E402
from ranlab_controller.store import Database, EventLog  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def client():
    try:
        c = docker.from_env()
        c.ping()
    except docker.errors.DockerException as e:
        pytest.skip(f"Docker not reachable: {e}")
    return c


def test_smo_container_prints_ru1_alarms(client, tmp_path: Path):
    db = Database(":memory:")
    bus = EventBus(EventLog(db))
    store = PackageStore(db, tmp_path / "pkgs")
    for pkg in ("dummy-oru", "dummy-smo"):
        store.import_bytes(build_package(ROOT / "examples/nodes" / pkg)[0])
    lab = load(ROOT / "examples/labs/smo-alarms.json")
    rt = DockerRuntime(client)
    hub = AgentHub(bus, tmp_path / "agents")
    hub.start()
    try:
        report = reconcile.up(
            lab,
            rt,
            FakeNetd(),
            find_init_binary(),
            packages=PackageResolver(store, client),
            agents=hub,
        )
        smo = next(c for c in report.containers if c.node == "smo")
        # ru1 has no links in this lab, so it warns that fh0 and mp0 are missing.
        deadline = time.monotonic() + 60
        logs = ""
        while time.monotonic() < deadline:
            logs = client.containers.get(smo.id).logs().decode()
            if "ALARM ru1 warn: interface missing" in logs and "carrier-active ok" in logs:
                break
            time.sleep(0.2)
        assert "smo: listening (routes: ru-alarms-to-smo)" in logs, logs
        assert "smo: ALARM ru1 warn: interface missing {'iface': 'fh0'}" in logs, logs
        assert "smo: ru1 stage carrier-active ok" in logs, logs
        assert "starting" not in logs  # ru1's info line is below the route's minLevel

        # An action on ru1 logs a warning, which reaches the SMO live.
        hub.invoke(lab.name, "ru1", "action", "reset_carrier", {"cc": 1})
        deadline = time.monotonic() + 15
        while "ALARM ru1 warn: carrier reset" not in logs and time.monotonic() < deadline:
            logs = client.containers.get(smo.id).logs().decode()
            time.sleep(0.2)
        assert "ALARM ru1 warn: carrier reset {'cc': 1}" in logs, logs
        table = hub.invoke(lab.name, "smo", "inspector", "alarms")
        assert table == [{"node": "ru1", "alarms": 3}]
    finally:
        reconcile.down(lab.name, rt, FakeNetd(), hub)
        hub.stop()
        for r in store.list():
            with contextlib.suppress(docker.errors.NotFound):
                client.images.remove(image_tag(r), force=True)

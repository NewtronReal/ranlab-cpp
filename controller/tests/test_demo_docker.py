"""The demo lab (examples/labs/fh-smoke.json) on real containers: the O-DU locks
to the grandmaster only through the routed ptp.announce events, and loses lock
when the grandmaster degrades. Skipped without Docker. (Its fabric is FakeNetd:
the interfaces don't exist, so init is not used; the nodes simulate.)"""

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


def stages(bus: EventBus, lab: str, node: str) -> list[tuple[str, str]]:
    evs = bus.log.after(0, lab=lab, node=node, topics=["node.stage"])
    return [(e.data["name"], e.data["status"]) for e in evs]


def wait_for(what, check, timeout: float = 60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if v := check():
            return v
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def test_du_locks_to_the_grandmaster_and_loses_lock_when_it_degrades(client, tmp_path: Path):
    db = Database(":memory:")
    bus = EventBus(EventLog(db))
    store = PackageStore(db, tmp_path / "pkgs")
    for pkg in ("ptp-gm", "dummy-odu", "dummy-oru"):
        store.import_bytes(build_package(ROOT / "examples/nodes" / pkg)[0])
    lab = load(ROOT / "examples/labs/fh-smoke.json")
    rt = DockerRuntime(client)
    hub = AgentHub(bus, tmp_path / "agents")
    hub.start()
    try:
        reconcile.up(lab, rt, FakeNetd(), None, packages=PackageResolver(store, client), agents=hub)
        wait_for(
            "du1 cplane-active", lambda: ("cplane-active", "ok") in stages(bus, lab.name, "du1")
        )
        du = stages(bus, lab.name, "du1")
        # Locked before the carrier came up, and only after a running wait.
        assert du.index(("ptp-locked", "running")) < du.index(("ptp-locked", "ok"))
        assert du.index(("ptp-locked", "ok")) < du.index(("carrier-setup", "ok"))
        sync = hub.invoke(lab.name, "du1", "inspector", "sync")
        assert sync["locked"] is True and sync["clockClass"] == 6 and sync["source"] == "gm"
        assert sync["grandmaster"] == "02:42:ac:ff:fe:00:00:01"

        # Degrade the grandmaster: the O-DU must notice from the next announce.
        assert hub.invoke(lab.name, "gm", "action", "set_clock_class", {"clockClass": 248}) == {
            "old": 6,
            "new": 248,
        }
        wait_for(
            "du1 to lose lock", lambda: ("ptp-locked", "failed") in stages(bus, lab.name, "du1"), 10
        )
        assert hub.invoke(lab.name, "du1", "inspector", "sync")["locked"] is False
        hub.invoke(lab.name, "gm", "action", "set_clock_class", {"clockClass": 6})
        wait_for(
            "du1 to lock again",
            lambda: stages(bus, lab.name, "du1")[-1] == ("ptp-locked", "ok"),
            10,
        )
        # The O-RU's warnings reached the O-DU through the other route.
        alarms = wait_for(
            "ru1 alarms at du1", lambda: hub.invoke(lab.name, "du1", "inspector", "alarms")
        )
        assert {"from": "ru1", "level": "warn", "message": "interface missing"} in alarms
    finally:
        reconcile.down(lab.name, rt, FakeNetd(), hub)
        hub.stop()
        for r in store.list():
            with contextlib.suppress(docker.errors.NotFound):
                client.images.remove(image_tag(r), force=True)

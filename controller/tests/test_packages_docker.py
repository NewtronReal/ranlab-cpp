"""The Phase 2 gate: the dummy O-RU deploys from its .rlpkg. Real Docker; skipped
when Docker is unreachable. netd is faked (the lab has no links), so no root needed:
the fabric side is covered by the e2e test."""

from __future__ import annotations

import contextlib
import json
import secrets
import time
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from fakes import FakeNetd  # noqa: E402
from ranlab_controller import reconcile  # noqa: E402
from ranlab_controller.agenthub import AgentHub  # noqa: E402
from ranlab_controller.lab import parse  # noqa: E402
from ranlab_controller.packages.build import build_package  # noqa: E402
from ranlab_controller.packages.images import (  # noqa: E402
    LABEL_PKG_SHA,
    ImageBuildError,
    PackageResolver,
    image_tag,
)
from ranlab_controller.packages.store import PackageStore  # noqa: E402
from ranlab_controller.runtime import DockerRuntime  # noqa: E402
from ranlab_controller.runtime.init import find_init_binary  # noqa: E402
from ranlab_controller.store import Database  # noqa: E402
from test_agenthub import Recorder  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/nodes/dummy-oru"


@pytest.fixture(scope="module")
def client():
    try:
        c = docker.from_env()
        c.ping()
    except docker.errors.DockerException as e:
        pytest.skip(f"Docker not reachable: {e}")
    return c


@pytest.fixture
def store(tmp_path: Path, client):
    s = PackageStore(Database(":memory:"), tmp_path / "pkgs")
    yield s
    for r in s.list():  # remove images this test built, even on failure
        with contextlib.suppress(docker.errors.NotFound):
            client.images.remove(image_tag(r), force=True)


def test_dummy_oru_deploys_from_its_zip_and_reports_stages(
    client, store: PackageStore, tmp_path: Path
):
    data, _, _ = build_package(EXAMPLE)
    record, _ = store.import_bytes(data)
    resolver = PackageResolver(store, client)
    # Start cold: another run (e.g. the UI's live gate) may have left this exact
    # image in the cache, and then nothing would be built.
    with contextlib.suppress(docker.errors.NotFound):
        client.images.remove(image_tag(record), force=True)

    rp = resolver.resolve("dummy-oru@1.2.0")
    assert resolver.builds == 1
    img = client.images.get(rp.image)
    assert img.labels[LABEL_PKG_SHA] == record.sha256
    resolver.resolve("dummy-oru@1.2.0")
    assert resolver.builds == 1  # cached by digest: built once

    name = f"pytest-{secrets.token_hex(3)}"
    lab = parse(
        json.dumps(
            {
                "schemaVersion": "0.1",
                "name": name,
                "switches": [{"name": "fh"}],
                "nodes": [{"name": "ru1", "package": "dummy-oru@1.2.0"}],
            }
        )
    )
    rt = DockerRuntime(client)
    rec = Recorder()
    hub = AgentHub(rec, tmp_path / "agents")
    hub.start()
    try:
        report = reconcile.up(
            lab, rt, FakeNetd(), find_init_binary(), packages=resolver, agents=hub
        )
        c = client.containers.get(report.containers[0].id)
        assert c.labels["io.ranlab.package"] == "dummy-oru@1.2.0"
        assert "NET_RAW" in c.attrs["HostConfig"]["CapAdd"]
        assert "LOG_LEVEL=info" in c.attrs["Config"]["Env"]
        logs = ""
        for _ in range(100):
            logs = c.logs().decode()
            if "stage carrier-active" in logs:
                break
            time.sleep(0.1)
        assert "stage boot" in logs and "stage carrier-active" in logs, logs
        assert "build type: debug" in logs  # build.args reached the Dockerfile
        assert "ranlab connected" in logs

        # The Phase 20 gate: the stages arrive as events, through the SDK and the hub.
        def stages(events):
            return [(d["name"], d["status"]) for t, _, _, d in events if t == "node.stage"]

        want = [
            (s, st)
            for s in ("boot", "netconf-up", "ptp-locked", "carrier-active")
            for st in ("running", "ok")
        ]
        deadline = time.monotonic() + 30
        while stages(rec.events) != want and time.monotonic() < deadline:
            time.sleep(0.1)
        assert stages(rec.events) == want
        assert rec.events[0][3]["state"] == "connected" and rec.events[0][3]["sdk"] == "python"
        assert {(lab_, node) for _, lab_, node, _ in rec.events} == {(name, "ru1")}

        # The Phase 21 gate: the controller reads the node's state through an inspector
        # and changes it with an action, inside the real container.
        assert hub.invoke(name, "ru1", "inspector", "carrier")["stage"] == "carrier-active"
        assert hub.invoke(name, "ru1", "action", "reset_carrier", {"cc": 2}) == {
            "ok": True,
            "resets": 1,
        }
        rows = hub.invoke(name, "ru1", "inspector", "sections")
        assert [r["cc"] for r in rows] == [2, 2, 2, 2]
    finally:
        reconcile.down(name, rt, FakeNetd(), hub)
        hub.stop()


def test_a_failing_build_reports_the_docker_output(client, store: PackageStore, tmp_path: Path):
    pkg = tmp_path / "broken"
    (pkg / "context").mkdir(parents=True)
    (pkg / "context/x").write_text("x")
    (pkg / "Dockerfile").write_text("FROM alpine:3.20\nRUN echo boom-marker && exit 3\n")
    (pkg / "node.json").write_text(
        json.dumps(
            {
                "schemaVersion": "0.1",
                "name": "broken",
                "version": "0.0.1",
                "kind": "custom",
                "build": {"dockerfile": "Dockerfile", "context": "context/"},
            }
        )
    )
    data, _, _ = build_package(pkg)
    store.import_bytes(data)
    with pytest.raises(ImageBuildError, match="boom-marker"):
        PackageResolver(store, client).resolve("broken@0.0.1")

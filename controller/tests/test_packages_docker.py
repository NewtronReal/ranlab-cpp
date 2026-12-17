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


def test_dummy_oru_deploys_from_its_zip(client, store: PackageStore):
    data, _, _ = build_package(EXAMPLE)
    record, _ = store.import_bytes(data)
    resolver = PackageResolver(store, client)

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
    try:
        report = reconcile.up(lab, rt, FakeNetd(), find_init_binary(), packages=resolver)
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
    finally:
        rt.remove_lab(name)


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

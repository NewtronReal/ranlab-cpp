"""The 5G example packages, built the way a deploy builds them: zipped by
`ranlab pkg build`, imported, and built by PackageResolver (docker-py's classic
builder, FROM the local base images). Skipped unless scripts/ran-images.sh has
built those base images.

The end-to-end check (core, gNB and UE attach, and the UE pings through the 5G
tunnel) is scripts/ran-smoke.sh; this test is about the packaging.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from ranlab_controller.packages.build import build_package  # noqa: E402
from ranlab_controller.packages.images import PackageResolver, image_tag  # noqa: E402
from ranlab_controller.packages.store import PackageStore  # noqa: E402
from ranlab_controller.store import Database  # noqa: E402

NODES = Path(__file__).resolve().parents[2] / "examples" / "nodes"
BASES = {
    "open5gs-core": "ranlab-ex/open5gs:2.7.6",
    "ocudu-gnb": "ranlab-ex/ocudu-gnb:26.10",
    "srsue": "ranlab-ex/srsue:23.11",
}
# Imports the wrapper (and so the SDK) without running it, and checks the
# program it would start is on PATH: with the image's own Python, which is
# 3.10 on the Ubuntu 22.04 bases.
PROBE = (
    "import json, shutil, sys; sys.path.insert(0, '/opt/ran'); import ran_node, ranlab; "
    "r = ran_node.load_role(json.load(open('/opt/ran/role.json'))); "
    "print(json.dumps({'python': sys.version.split()[0], 'role': r.name, "
    "'program': shutil.which(r.command[0]) is not None, "
    "'stdbuf': shutil.which('stdbuf') is not None}))"
)


@pytest.fixture(scope="module")
def client():
    try:
        c = docker.from_env()
        c.ping()
    except docker.errors.DockerException as e:
        pytest.skip(f"Docker not reachable: {e}")
    return c


@pytest.mark.parametrize("pkg", sorted(BASES))
def test_package_builds_from_its_base_and_its_wrapper_runs(client, tmp_path: Path, pkg: str):
    try:
        client.images.get(BASES[pkg])
    except docker.errors.ImageNotFound:
        pytest.skip(f"{BASES[pkg]} not built (scripts/ran-images.sh)")
    store = PackageStore(Database(":memory:"), tmp_path / "pkgs")
    record, _ = store.import_bytes(build_package(NODES / pkg)[0])
    try:
        rp = PackageResolver(store, client).resolve(f"{record.name}@{record.version}")
        out = client.containers.run(rp.image, ["python3", "-c", PROBE], remove=True)
        got = json.loads(out.decode().strip().splitlines()[-1])
        assert got["role"] == json.loads((NODES / pkg / "context/role.json").read_text())["name"]
        assert got["program"] and got["stdbuf"], got
        assert tuple(int(x) for x in got["python"].split(".")[:2]) >= (3, 9)  # the SDK's floor
    finally:
        with contextlib.suppress(docker.errors.NotFound):
            client.images.remove(image_tag(record), force=True)

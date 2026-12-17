"""Manifest checks, capability policy, the package store, reproducible builds,
and package nodes in the reconciler and the API (Docker faked)."""

from __future__ import annotations

import copy
import io
import json
import zipfile
from pathlib import Path

import pytest
from fakes import FakeNetd, FakeRuntime
from fastapi.testclient import TestClient
from ranlab_controller import reconcile
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.events import EventBus
from ranlab_controller.api.service import MemoryStore
from ranlab_controller.cli import run
from ranlab_controller.lab import parse
from ranlab_controller.packages import PackageError, open_package
from ranlab_controller.packages.build import build_package
from ranlab_controller.packages.images import ResolvedPackage
from ranlab_controller.packages.manifest import check_capabilities, parse_manifest
from ranlab_controller.packages.store import PackageConflict, PackageNotFound, PackageStore
from ranlab_controller.store import Database, EventLog

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/nodes/dummy-oru"
MANIFEST = json.loads((EXAMPLE / "node.json").read_text())


def zip_of(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def package(manifest: dict | None = None, **extra: bytes) -> bytes:
    m = manifest or MANIFEST
    files = {
        "node.json": json.dumps(m).encode(),
        "Dockerfile": b"FROM alpine\n",
        "context/x": b"x",
        "apis/openapi.yaml": b"openapi: 3.1.0\n",
    }
    files.update({k.replace("__", "/"): v for k, v in extra.items()})
    return zip_of(files)


def problems(data: bytes) -> str:
    with pytest.raises(PackageError) as e:
        pkg = open_package(data)
        check_capabilities(parse_manifest(pkg.manifest(), set(pkg.files)))
    return str(e.value)


def changed(**patch) -> dict:
    m = copy.deepcopy(MANIFEST)
    for path, value in patch.items():
        *parents, leaf = path.split("__")
        node = m
        for p in parents:
            node = node[p]
        if value is None:
            del node[leaf]
        else:
            node[leaf] = value
    return m


# --- manifest ---------------------------------------------------------------


def test_the_example_manifest_is_valid():
    pkg = open_package(package())
    m = parse_manifest(pkg.manifest(), set(pkg.files))
    assert (m.ref, m.kind, m.capabilities) == ("dummy-oru@1.2.0", "oru", ("NET_RAW",))


@pytest.mark.parametrize(
    ("manifest", "reason"),
    [
        (changed(color="red"), "Additional properties are not allowed"),  # unknown field
        (changed(kind="toaster"), "'toaster' is not one of"),
        (changed(image="alpine:3.20"), "is not valid under any of"),  # both build and image
        (changed(build=None), "is not valid under any of"),  # neither
        (changed(runtime__capabilities=["CAP_NET_RAW"]), "/runtime/capabilities/0"),
        (
            changed(interfaces=[{"name": "fh0", "mode": "access", "vlan": 1}] * 2),
            "interface 'fh0' is declared twice",
        ),
        (changed(health={"type": "stage", "stage": "on-fire"}), "health stage 'on-fire'"),
        (changed(build={"dockerfile": "Containerfile"}), "build.dockerfile 'Containerfile'"),
        (changed(build={"dockerfile": "Dockerfile", "context": "../../"}), "leaves the package"),
        (changed(build={"dockerfile": "Dockerfile", "context": "nope/"}), "is empty or missing"),
        (
            changed(apis=[{"name": "d", "protocol": "http", "port": 80, "spec": "x.yaml"}]),
            "spec 'x.yaml' is not in the package",
        ),
    ],
)
def test_bad_manifests(manifest: dict, reason: str):
    assert reason in problems(package(manifest))


def test_manifest_is_not_json():
    assert "not valid JSON" in problems(zip_of({"node.json": b"{nope"}))


def test_capabilities_outside_the_allowlist(monkeypatch: pytest.MonkeyPatch):
    risky = package(changed(runtime__capabilities=["NET_RAW", "SYS_ADMIN", "SYS_MODULE"]))
    msg = problems(risky)
    assert "SYS_ADMIN, SYS_MODULE" in msg and "RANLAB_ALLOW_CAPS=SYS_ADMIN,SYS_MODULE" in msg
    monkeypatch.setenv("RANLAB_ALLOW_CAPS", "sys_admin, SYS_MODULE")  # the admin opts in
    pkg = open_package(risky)
    check_capabilities(parse_manifest(pkg.manifest(), set(pkg.files)))


def test_privileged_is_not_expressible():
    assert "Additional properties" in problems(package(changed(runtime__privileged=True)))


# --- store ------------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> PackageStore:
    return PackageStore(Database(":memory:"), tmp_path / "pkgs")


def test_import_is_idempotent_and_versions_are_immutable(store: PackageStore):
    data = package()
    rec, created = store.import_bytes(data)
    assert created and rec.ref == "dummy-oru@1.2.0"
    assert store.path(rec.sha256).read_bytes() == data
    again, created = store.import_bytes(data)
    assert not created and again.sha256 == rec.sha256
    with pytest.raises(PackageConflict, match=r"already imported with different content"):
        store.import_bytes(package(extra=b"changed"))
    assert [r.ref for r in store.list()] == ["dummy-oru@1.2.0"]
    assert list(store.directory.iterdir()) == [store.path(rec.sha256)]  # no temp files left


def test_get_and_refs(store: PackageStore):
    store.import_bytes(package())
    assert store.get("dummy-oru@1.2.0").kind == "oru"
    with pytest.raises(PackageNotFound, match="is not imported"):
        store.get("dummy-oru@9.9.9")
    with pytest.raises(PackageNotFound, match="name@version"):
        store.get("dummy-oru")


def test_tampered_store_file_is_detected(store: PackageStore):
    rec, _ = store.import_bytes(package())
    store.path(rec.sha256).write_bytes(package(extra=b"evil"))
    with pytest.raises(PackageError, match="digest mismatch"):
        store.open(rec)


def test_import_refuses_unsafe_packages(store: PackageStore):
    with pytest.raises(PackageError, match=r"'..' path component"):
        store.import_bytes(package(**{"..__x": b"x"}))
    assert store.list() == [] and not any(store.directory.iterdir())


# --- build ------------------------------------------------------------------


def test_build_is_reproducible_and_keeps_exec_bits(tmp_path: Path):
    a, m, archive = build_package(EXAMPLE)
    b, _, _ = build_package(EXAMPLE)
    assert a == b and m.ref == "dummy-oru@1.2.0"
    assert archive.executable == {"context/oru_sim.py"}
    archive.extract(tmp_path / "x")
    assert (tmp_path / "x/context/oru_sim.py").stat().st_mode & 0o111
    # node.json says sdk.language = python: the SDK is in the zip, not in the directory.
    assert "context/ranlab/_node.py" in archive.files
    assert not (EXAMPLE / "context/ranlab").exists()


def test_sdk_vendoring_rules(tmp_path: Path, monkeypatch):
    from ranlab_controller.packages import build

    d = tmp_path / "pkg"
    (d / "context/ranlab").mkdir(parents=True)
    (d / "Dockerfile").write_text("FROM alpine\n")
    (d / "apis").mkdir()
    (d / "apis/openapi.yaml").write_text("openapi: 3.1.0\n")
    (d / "node.json").write_text(json.dumps(MANIFEST))
    (d / "context/ranlab/__init__.py").write_text("# the package's own SDK copy\n")
    _, _, archive = build_package(d)  # its own copy wins
    assert archive.read("context/ranlab/__init__.py") == b"# the package's own SDK copy\n"
    assert "context/ranlab/_node.py" not in archive.files
    (d / "context/ranlab/__init__.py").unlink()
    (d / "context/x").write_text("x")
    monkeypatch.setattr(build, "python_sdk_files", lambda: None)  # SDK not installed
    with pytest.raises(PackageError, match="requires the ranlab Python SDK"):
        build_package(d)


def test_build_refuses_symlinks_and_bad_manifests(tmp_path: Path):
    d = tmp_path / "pkg"
    d.mkdir()
    (d / "node.json").write_text(json.dumps(MANIFEST))
    (d / "Dockerfile").write_text("FROM alpine\n")
    (d / "context").mkdir()
    (d / "context/link").symlink_to("/etc/passwd")
    with pytest.raises(PackageError, match="symlinks are not allowed"):
        build_package(d)
    (d / "context/link").unlink()
    (d / "context/x").write_text("x")
    with pytest.raises(PackageError, match=r"spec 'apis/openapi.yaml'"):
        build_package(d)


def test_cli_build_import_list(tmp_path: Path):
    out, err = io.StringIO(), io.StringIO()
    rlpkg = tmp_path / "oru.rlpkg"
    db = str(tmp_path / "r.db")
    assert run(["pkg", "build", str(EXAMPLE), "-o", str(rlpkg)], out, err) == 0, err.getvalue()
    assert "dummy-oru@1.2.0" in out.getvalue()
    assert run(["pkg", "import", str(rlpkg), "--db", db], out, err) == 0, err.getvalue()
    assert run(["pkg", "import", str(rlpkg), "--db", db], out, err) == 0
    assert "(already imported)" in out.getvalue()
    out = io.StringIO()
    assert run(["pkg", "list", "--db", db], out, err) == 0
    assert out.getvalue().startswith("dummy-oru@1.2.0")
    bad = tmp_path / "bad.rlpkg"
    bad.write_bytes(zip_of({"node.json": b"{}", "../x": b""}))
    err = io.StringIO()
    assert run(["pkg", "import", str(bad), "--db", db], out, err) != 0
    assert "'..' path component" in err.getvalue()


# --- reconcile and API --------------------------------------------------------

LAB = {
    "schemaVersion": "0.1",
    "name": "pk",
    "nodes": [{"name": "ru1", "package": "dummy-oru@1.2.0", "env": {"LOG_LEVEL": "debug"}}],
    "switches": [{"name": "fh"}],
    "links": [{"node": "ru1", "iface": "fh0", "switch": "fh", "mode": "access", "vlan": 100}],
}


class SpecRuntime(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.specs: list = []

    def ensure_node(self, spec):
        self.specs.append(spec)
        return super().ensure_node(spec)


class FakeResolver:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def resolve(self, ref: str) -> ResolvedPackage:
        self.calls.append(ref)
        if ref != "dummy-oru@1.2.0":
            raise PackageNotFound(f"package {ref} is not imported")
        return ResolvedPackage(
            ref,
            "ranlab-pkg/dummy-oru:1.2.0-abc",
            ("/usr/bin/oru-sim",),
            {"LOG_LEVEL": "info", "MODE": "sim"},
            ("NET_RAW",),
            frozenset({"fh0", "mp0"}),
        )


def test_package_node_container_spec():
    rt = SpecRuntime()
    reconcile.up(parse(json.dumps(LAB)), rt, FakeNetd(), packages=FakeResolver())
    spec = rt.specs[0]
    assert spec.image == "ranlab-pkg/dummy-oru:1.2.0-abc"
    assert spec.command == ("/usr/bin/oru-sim",)
    env = dict(spec.env)
    assert env["LOG_LEVEL"] == "debug" and env["MODE"] == "sim"  # the lab overrides the package
    assert "NET_RAW" in spec.cap_add
    assert dict(spec.labels)["io.ranlab.package"] == "dummy-oru@1.2.0"


def test_link_to_an_undeclared_interface_fails_before_anything_starts():
    lab = copy.deepcopy(LAB)
    lab["links"][0]["iface"] = "eth9"
    rt = SpecRuntime()
    with pytest.raises(reconcile.LabError, match=r"has no interface 'eth9' \(declared: fh0, mp0\)"):
        reconcile.up(parse(json.dumps(lab)), rt, FakeNetd(), packages=FakeResolver())
    assert rt.specs == [] and rt.containers == {}


def test_missing_package_or_store_fails_before_anything_starts():
    lab = copy.deepcopy(LAB)
    lab["nodes"][0]["package"] = "dummy-oru@0.0.1"
    rt = SpecRuntime()
    with pytest.raises(PackageNotFound):
        reconcile.up(parse(json.dumps(lab)), rt, FakeNetd(), packages=FakeResolver())
    with pytest.raises(reconcile.LabError, match="no package store"):
        reconcile.up(parse(json.dumps(LAB)), rt, FakeNetd())
    assert rt.containers == {}


def make_api(tmp_path: Path, resolver=None):
    db = Database(":memory:")
    bus = EventBus(EventLog(db))
    store = PackageStore(db, tmp_path / "pkgs")
    netd = FakeNetd()
    service = LabService(
        MemoryStore(), SpecRuntime, netd.session, events=bus, packages=resolver or FakeResolver()
    )
    return TestClient(create_app(service, bus=bus, packages=store)), bus


def test_api_package_import_get_list(tmp_path: Path):
    client, bus = make_api(tmp_path)
    data, _, archive = build_package(EXAMPLE)
    r = client.post("/api/v1/packages", content=data, headers={"content-type": "application/zip"})
    assert r.status_code == 201, r.text
    assert r.headers["location"] == "/api/v1/packages/dummy-oru@1.2.0"
    assert r.json()["sha256"] == archive.sha256
    again = client.post(
        "/api/v1/packages", content=data, headers={"content-type": "application/zip"}
    )
    assert again.status_code == 200
    assert client.get("/api/v1/packages/dummy-oru@1.2.0").json()["kind"] == "oru"
    assert [p["ref"] for p in client.get("/api/v1/packages").json()] == ["dummy-oru@1.2.0"]
    assert client.get("/api/v1/packages/nope@1").status_code == 404
    topics = [e.topic for e in bus.log.after(0, limit=100)]
    assert topics.count("package.imported") == 1


def test_api_rejects_bad_packages(tmp_path: Path):
    client, _ = make_api(tmp_path)
    r = client.post("/api/v1/packages", content=b"x", headers={"content-type": "text/plain"})
    assert r.status_code == 415
    evil = zip_of({"node.json": b"{}", "/etc/x": b""})
    r = client.post("/api/v1/packages", content=evil, headers={"content-type": "application/zip"})
    assert r.status_code == 422
    assert any("absolute path" in p["message"] for p in r.json()["problems"])
    client.post("/api/v1/packages", content=package(), headers={"content-type": "application/zip"})
    r = client.post(
        "/api/v1/packages",
        content=package(extra=b"other"),
        headers={"content-type": "application/zip"},
    )
    assert r.status_code == 409


def test_api_deploy_with_a_bad_link_is_a_conflict(tmp_path: Path):
    client, _ = make_api(tmp_path)
    lab = copy.deepcopy(LAB)
    lab["links"][0]["iface"] = "eth9"
    assert client.post("/api/v1/labs", json=lab).status_code == 201
    r = client.post("/api/v1/labs/pk/deploy")
    assert r.status_code == 409 and "has no interface 'eth9'" in r.json()["detail"]

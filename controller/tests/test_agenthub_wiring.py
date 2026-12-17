"""The hub in a deployment: sockets opened per node, mounted, closed on down;
and over real Docker, a node connecting through its mounted socket."""

from __future__ import annotations

import dataclasses
import json
import secrets
from pathlib import Path

import pytest
from fakes import FakeNetd, FakeRuntime
from ranlab_controller import reconcile
from ranlab_controller.agenthub import AgentHub
from ranlab_controller.lab import parse
from ranlab_controller.packages.images import ResolvedPackage
from ranlab_controller.runtime import container_spec
from ranlab_controller.runtime import docker as rdocker
from test_agenthub import Recorder

LAB = {
    "schemaVersion": "0.1",
    "name": "w",
    "switches": [{"name": "sw"}],
    "nodes": [
        {"name": "a", "image": "alpine:3.20", "command": ["sleep", "1"]},
        {"name": "b", "image": "alpine:3.20", "command": ["x"], "logging": {"level": "debug"}},
        {"name": "c", "package": "p@1.0.0"},
    ],
}


class FakeAgents:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.opened: list[tuple[str, str, str]] = []
        self.closed: list[str] = []

    def open_node(self, lab: str, node: str, log_level: str = "info") -> Path:
        self.opened.append((lab, node, log_level))
        return self.tmp / lab / node

    def set_routes(self, lab: str, streams: list) -> None:
        self.routes = (lab, list(streams))

    def close_lab(self, lab: str) -> None:
        self.closed.append(lab)


class Resolver:
    def resolve(self, ref: str) -> ResolvedPackage:
        return ResolvedPackage(ref, "img", ("run",), {}, (), frozenset(), log_level="warn")


class SpecRuntime(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.specs: dict = {}

    def ensure_node(self, spec):
        self.specs[spec.hostname] = spec
        return super().ensure_node(spec)


def test_up_opens_a_socket_per_node_with_its_log_level(tmp_path: Path):
    agents, rt = FakeAgents(tmp_path), SpecRuntime()
    reconcile.up(parse(json.dumps(LAB)), rt, FakeNetd(), packages=Resolver(), agents=agents)
    # lab file > package default > info
    assert agents.opened == [("w", "a", "info"), ("w", "b", "debug"), ("w", "c", "warn")]
    assert (str(tmp_path / "w/a"), "/run/ranlab") in rt.specs["a"].mounts
    reconcile.down("w", rt, FakeNetd(), agents)
    assert agents.closed == ["w"]


def test_selinux_decides_the_label_option(monkeypatch, tmp_path: Path):
    lab = parse(json.dumps(LAB))
    monkeypatch.setattr(rdocker, "selinux_blocks_agent_socket", lambda: True)
    with_agent = container_spec(lab, lab.nodes[0], agent_dir=tmp_path)
    assert with_agent.security_opt == ("label=disable",)
    assert container_spec(lab, lab.nodes[0]).security_opt == ()  # no socket, no change
    monkeypatch.setattr(rdocker, "selinux_blocks_agent_socket", lambda: False)
    assert container_spec(lab, lab.nodes[0], agent_dir=tmp_path).security_opt == ()


def test_selinux_detection(monkeypatch):
    monkeypatch.setenv("RANLAB_AGENT_SELINUX", "keep")
    assert rdocker.selinux_blocks_agent_socket() is False
    monkeypatch.delenv("RANLAB_AGENT_SELINUX")
    enforce = Path("/sys/fs/selinux/enforce")
    expected = enforce.exists() and enforce.read_text().strip() == "1"
    assert rdocker.selinux_blocks_agent_socket() is (
        expected or rdocker._daemon_labels_containers()
    )


def test_selinux_detection_inside_a_container_asks_the_daemon(monkeypatch, tmp_path: Path):
    """Docker hides /sys/fs/selinux in containers: ranlab-api's own image must
    still learn that its nodes get SELinux labels, from the daemon."""
    monkeypatch.delenv("RANLAB_AGENT_SELINUX", raising=False)
    monkeypatch.setattr(rdocker, "SELINUX_ENFORCE", tmp_path / "missing")
    for options, blocks in (
        (["name=seccomp,profile=builtin", "name=selinux"], True),
        (["name=seccomp,profile=builtin", "name=apparmor"], False),
        (None, False),
    ):

        class Client:
            def info(self, options=options):
                return {"SecurityOptions": options}

        rdocker._daemon_labels_containers.cache_clear()
        monkeypatch.setattr(rdocker.docker, "from_env", Client)
        assert rdocker.selinux_blocks_agent_socket() is blocks, options
    # Enforcing selinuxfs answers without asking; "keep" overrides everything.
    (tmp_path / "enforce").write_text("1\n")
    monkeypatch.setattr(rdocker, "SELINUX_ENFORCE", tmp_path / "enforce")
    assert rdocker.selinux_blocks_agent_socket() is True
    monkeypatch.setenv("RANLAB_AGENT_SELINUX", "keep")
    assert rdocker.selinux_blocks_agent_socket() is False
    rdocker._daemon_labels_containers.cache_clear()


def test_digest_is_unchanged_for_specs_without_security_options():
    # Adding the field must not make every running container look drifted: the
    # digest of a spec without security options is computed exactly as before.
    import hashlib

    lab = parse(json.dumps(LAB))
    spec = container_spec(lab, lab.nodes[0])
    before = json.dumps(
        {
            k: getattr(spec, k)
            for k in (
                "name",
                "image",
                "command",
                "hostname",
                "env",
                "labels",
                "network",
                "cap_add",
                "entrypoint",
                "mounts",
            )
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    assert spec.digest() == hashlib.sha256(before.encode()).hexdigest()[:16]
    labeled = dataclasses.replace(spec, security_opt=("label=disable",))
    assert labeled.digest() != spec.digest()


def test_serve_starts_the_hub_and_reopens_deployed_labs(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from ranlab_controller.api import main
    from ranlab_controller.state import LabStatus

    monkeypatch.setenv("RANLAB_AGENT_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("RANLAB_PACKAGES", str(tmp_path / "pkgs"))
    app = main.build_app(str(tmp_path / "nosock"), str(tmp_path / "r.db"))
    with TestClient(app) as client:
        assert (
            client.post("/api/v1/labs", json={**LAB, "nodes": LAB["nodes"][:2]}).status_code == 201
        )
    # Pretend the lab was deployed before a restart.
    from ranlab_controller.store import Database, SqliteLabStore

    store = SqliteLabStore(Database(tmp_path / "r.db"))
    stored = store.get("w")
    store.put(dataclasses.replace(stored, status=LabStatus.DEPLOYED))
    app = main.build_app(str(tmp_path / "nosock"), str(tmp_path / "r.db"))
    with TestClient(app):
        assert (tmp_path / "agents/w/a/agent.sock").is_socket()
        assert (tmp_path / "agents/w/b/agent.sock").is_socket()
    assert not (tmp_path / "agents/w").exists()  # the hub closed on shutdown


# --- real Docker ---------------------------------------------------------------

CLIENT = r"""
import json, os, socket, struct
s = socket.socket(socket.AF_UNIX)
s.connect("/run/ranlab/agent.sock")
def send(m):
    d = json.dumps(m).encode(); s.sendall(struct.pack(">I", len(d)) + d)
send({"type": "hello", "protocol": 1, "sdk": "probe", "version": "0", "pid": os.getpid()})
n = struct.unpack(">I", s.recv(4))[0]
print(s.recv(n).decode(), flush=True)
send({"type": "stage", "name": "boot", "status": "ok"})
s.recv(1)  # stay connected until the hub closes the socket
"""


def test_a_container_reports_through_its_mounted_socket(tmp_path: Path):
    docker = pytest.importorskip("docker")
    try:
        client = docker.from_env()
        client.ping()
        client.images.get("python:latest")
    except docker.errors.ImageNotFound:
        pytest.skip("python:latest is not pulled; not pulling 1 GB in a test")
    except docker.errors.DockerException as e:
        pytest.skip(f"Docker not reachable: {e}")
    from ranlab_controller.runtime import DockerRuntime

    name = f"pytest-{secrets.token_hex(3)}"
    lab = parse(
        json.dumps(
            {
                "schemaVersion": "0.1",
                "name": name,
                "switches": [{"name": "sw"}],
                "nodes": [
                    {
                        "name": "ru1",
                        "image": "python:latest",
                        "command": ["python", "-c", CLIENT],
                        "logging": {"level": "warn"},
                    }
                ],
            }
        )
    )
    rec = Recorder()
    rt = DockerRuntime(client)
    with AgentHub(rec, tmp_path / "agents") as hub:
        try:
            report = reconcile.up(lab, rt, FakeNetd(), agents=hub)
            events = rec.wait(2, timeout=60)
            assert events[0][:3] == ("node.agent", name, "ru1")
            assert events[0][3]["state"] == "connected" and events[0][3]["sdk"] == "probe"
            assert events[1] == (
                "node.stage",
                name,
                "ru1",
                {"name": "boot", "status": "ok", "detail": {}},
            )
            out = client.containers.get(report.containers[0].id).logs().decode()
            assert '"logLevel":"warn"' in out and f'"lab":"{name}"' in out
        finally:
            reconcile.down(name, rt, FakeNetd(), hub)
    assert not (tmp_path / "agents" / name).exists()

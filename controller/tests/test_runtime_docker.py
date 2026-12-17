"""DockerRuntime against a real Docker Engine. Skipped when Docker is unreachable.

Every test uses a fresh, random lab name and removes it afterwards, even on
failure, so no containers are left behind and nothing else is touched.
"""

import contextlib
import dataclasses
import json
import secrets

import pytest

docker = pytest.importorskip("docker")

from ranlab_controller.lab import parse  # noqa: E402
from ranlab_controller.runtime import (  # noqa: E402
    LABEL_LAB,
    DockerRuntime,
    RuntimeError_,
    container_spec,
    mgmt_network_name,
)

IMAGE = "alpine:3.20"


@pytest.fixture(scope="module")
def client():
    try:
        c = docker.from_env()
        c.ping()
    except docker.errors.DockerException as e:
        pytest.skip(f"Docker not reachable: {e}")
    return c


@pytest.fixture
def lab(client):
    name = f"pytest-{secrets.token_hex(3)}"
    node = {"image": IMAGE, "command": ["sleep", "infinity"]}
    doc = json.dumps(
        {
            "schemaVersion": "0.1",
            "name": name,
            "switches": [{"name": "sw0"}],
            "nodes": [{"name": "a", **node}, {"name": "b", **node}],
        }
    )
    lab = parse(doc)
    yield lab
    DockerRuntime(client).remove_lab(name)  # cleanup even if the test failed


def test_up_creates_network_and_running_containers(client, lab):
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    pids = [rt.ensure_node(container_spec(lab, n)).pid for n in lab.nodes]
    assert all(p > 0 for p in pids)
    net = client.networks.get(mgmt_network_name(lab.name))
    attached = {c.name for c in net.containers}
    assert attached == {f"ranlab-{lab.name}-a", f"ranlab-{lab.name}-b"}
    # The PID is a live host process. (Opening /proc/<pid>/ns/net needs ptrace-level
    # access to a root-owned process, which is netd's job, not this test's.)
    import os

    assert os.path.isdir(f"/proc/{pids[0]}")
    assert [n.node for n in rt.list_lab(lab.name)] == ["a", "b"]


def test_ensure_is_idempotent(client, lab):
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    rt.ensure_network(lab.name)
    spec = container_spec(lab, lab.nodes[0])
    first = rt.ensure_node(spec)
    second = rt.ensure_node(spec)
    assert first.id == second.id and first.pid == second.pid


def test_stopped_container_is_restarted(client, lab):
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    spec = container_spec(lab, lab.nodes[0])
    first = rt.ensure_node(spec)
    client.containers.get(first.id).stop(timeout=0)
    again = rt.ensure_node(spec)
    assert again.id == first.id and again.pid > 0


def test_changed_spec_replaces_container(client, lab):
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    first = rt.ensure_node(container_spec(lab, lab.nodes[0]))
    changed = container_spec(lab, lab.nodes[0], cap_add=("NET_ADMIN",))
    second = rt.ensure_node(changed)
    assert second.id != first.id
    assert client.containers.get(second.id).attrs["HostConfig"]["CapAdd"] == ["NET_ADMIN"]


def test_missing_executable_fails_at_start(client, lab):
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    spec = container_spec(lab, lab.nodes[0])
    bad = dataclasses.replace(spec, command=("/no/such/binary",))
    with pytest.raises(RuntimeError_, match="start container"):
        rt.ensure_node(bad)


def test_exited_container_reports_logs_hint(client, lab):
    # A command that exits right after starting may or may not be caught by
    # ensure_node (a race); once it has exited, asking for its PID must explain.
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    spec = dataclasses.replace(container_spec(lab, lab.nodes[0]), command=("false",))
    with contextlib.suppress(RuntimeError_):
        rt.ensure_node(spec)
    client.containers.get(spec.name).wait(timeout=10)
    with pytest.raises(RuntimeError_, match="docker logs"):
        rt.node_pid(lab.name, "a")


def test_refuses_foreign_container_with_our_name(client, lab):
    name = f"ranlab-{lab.name}-a"
    client.containers.create(IMAGE, command=["true"], name=name)  # no ranlab labels
    try:
        rt = DockerRuntime(client)
        rt.ensure_network(lab.name)
        with pytest.raises(RuntimeError_, match="did not create"):
            rt.ensure_node(container_spec(lab, lab.nodes[0]))
        rt.remove_lab(lab.name)
        assert client.containers.get(name)  # untouched: it has no ranlab labels
    finally:
        client.containers.get(name).remove(force=True)


def test_down_removes_everything_and_is_idempotent(client, lab):
    rt = DockerRuntime(client)
    rt.ensure_network(lab.name)
    for n in lab.nodes:
        rt.ensure_node(container_spec(lab, n))
    assert rt.remove_lab(lab.name) == 2
    assert client.containers.list(all=True, filters={"label": f"{LABEL_LAB}={lab.name}"}) == []
    assert client.networks.list(names=[mgmt_network_name(lab.name)]) == []
    assert rt.remove_lab(lab.name) == 0

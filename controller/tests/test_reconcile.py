"""The reconciler with recording fakes: order of steps, requests, and the init wrapper."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from ranlab_controller import reconcile
from ranlab_controller.lab import load
from ranlab_controller.runtime import NodeContainer
from ranlab_controller.runtime.init import is_static_elf, wrap_command

ROOT = Path(__file__).resolve().parents[2]
PROTO = Draft202012Validator(json.loads((ROOT / "proto/netd.schema.json").read_text()))


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.specs = []

    def ensure_network(self, lab):
        self.calls.append(f"network {lab}")

    def ensure_node(self, spec):
        self.calls.append(f"node {spec.hostname}")
        self.specs.append(spec)
        return NodeContainer(
            node=spec.hostname, id="id-" + spec.hostname, name=spec.name, pid=1000 + len(self.specs)
        )

    def image_command(self, image):
        self.calls.append(f"inspect {image}")
        return ("/docker-entrypoint.sh", "serve")

    def remove_lab(self, lab):
        self.calls.append(f"remove {lab}")
        return 3


class FakeNetd:
    """Records requests, checks each against proto/netd.schema.json, remembers state."""

    def __init__(self, fail_hello: bool = False, caps: bool = True) -> None:
        self.requests: list[dict] = []
        self.existing: set[str] = set()
        self.impairments: dict[str, dict] = {}
        self.fail_hello = fail_hello
        self.caps = caps

    def _record(self, op, **args):
        req = {"id": len(self.requests) + 1, "op": op, "args": args}
        errors = [e.message for e in PROTO.iter_errors(req)]
        assert not errors, (req, errors)
        self.requests.append(req)

    def hello(self):
        self._record("hello")
        if self.fail_hello:
            raise reconcile_error()
        c = self.caps
        caps = {"net_admin": c, "sys_admin": c, "sys_ptrace": c, "net_raw": c}
        return {"protocol": 1, "capabilities": caps}

    def ensure_switch(self, lab, switch):
        self._record("ensure_switch", lab=lab, switch=switch)
        key = f"sw/{switch}"
        changed = key not in self.existing
        self.existing.add(key)
        return {"name": "rlbr-x", "changed": changed}

    def ensure_port(self, **args):
        self._record("ensure_port", **args)
        key = f"port/{args['node']}/{args['iface']}"
        changed = key not in self.existing
        self.existing.add(key)
        return {"name": "rl-x", "changed": changed}

    def capture_start(self, lab, node, iface):
        self._record("capture_start", lab=lab, node=node, iface=iface)
        return {"name": "rl-x", "changed": True}

    def ensure_impairment(self, **args):
        self._record("ensure_impairment", **args)
        key = f"imp/{args['node']}/{args['iface']}"
        settings = {k: v for k, v in args.items() if k not in ("lab", "node", "iface")}
        changed = self.impairments.get(key, {}) != settings
        self.impairments[key] = settings
        return {"name": "rl-x", "changed": changed}

    def teardown(self, lab):
        self._record("teardown", lab=lab)
        return ["rl-a", "rlbr-x"]


def reconcile_error():
    from ranlab_controller.netd import NetdUnavailable

    return NetdUnavailable("no netd")


@pytest.fixture
def two_node():
    return load(ROOT / "examples/labs/two-node-vlan.json")


@pytest.fixture
def trunk_lab():
    from ranlab_controller.lab import parse

    node = {"image": "alpine:3.20", "command": ["sleep", "infinity"]}
    return parse(
        json.dumps(
            {
                "schemaVersion": "0.1",
                "name": "trunky",
                "switches": [{"name": "sw0"}],
                "nodes": [{"name": "du", **node}, {"name": "ru", **node}],
                "links": [
                    {
                        "node": "du",
                        "iface": "fh0",
                        "switch": "sw0",
                        "mode": "trunk",
                        "vlans": [100, 200],
                        "mtu": 9000,
                    },
                    {
                        "node": "ru",
                        "iface": "fh0",
                        "switch": "sw0",
                        "mode": "access",
                        "vlan": 100,
                        "state": "down",
                    },
                ],
            }
        )
    )


def test_up_order_hello_containers_switches_ports(two_node):
    rt, nd = FakeRuntime(), FakeNetd()
    report = reconcile.up(two_node, rt, nd)
    assert rt.calls == ["network two-node-vlan", "node a", "node b", "node c"]
    ops = [r["op"] for r in nd.requests]
    # Each port is captured as soon as it exists.
    assert (
        ops
        == ["hello", "ensure_switch"]
        + [
            "ensure_port",
            "ensure_impairment",
            "capture_start",
        ]
        * 3
    )
    ports = [r["args"] for r in nd.requests if r["op"] == "ensure_port"]
    captured = [r["args"] for r in nd.requests if r["op"] == "capture_start"]
    assert [(p["node"], p["iface"]) for p in ports] == [(c["node"], c["iface"]) for c in captured]
    # Each port goes to its own node's PID.
    pids = {c.node: c.pid for c in report.containers}
    for req in ports:
        assert req["pid"] == pids[req["node"]]
    assert len(report.changed) == 4  # capture is not a lab change


def test_second_up_reports_no_changes(two_node):
    rt, nd = FakeRuntime(), FakeNetd()
    reconcile.up(two_node, rt, nd)
    assert reconcile.up(two_node, rt, nd).changed == []


def test_no_netd_means_no_containers(two_node):
    rt = FakeRuntime()
    with pytest.raises(Exception, match="no netd"):
        reconcile.up(two_node, rt, FakeNetd(fail_hello=True))
    assert rt.calls == []  # failed before touching Docker


def test_unprivileged_netd_fails_before_docker_with_the_fix(two_node):
    rt = FakeRuntime()
    with pytest.raises(
        Exception, match="CAP_NET_ADMIN, CAP_SYS_ADMIN, CAP_SYS_PTRACE, CAP_NET_RAW"
    ) as e:
        reconcile.up(two_node, rt, FakeNetd(caps=False))
    assert "setcap cap_net_admin,cap_sys_admin,cap_sys_ptrace,cap_net_raw+ep" in str(e.value)
    assert rt.calls == []


def test_trunk_and_access_requests_match_the_protocol(trunk_lab):
    nd = FakeNetd()
    reconcile.up(trunk_lab, FakeRuntime(), nd)  # every request is schema-checked
    du, ru = (r["args"] for r in nd.requests if r["op"] == "ensure_port")
    assert (du["mode"], du["vlans"], du["mtu"], "vlan" in du) == ("trunk", [100, 200], 9000, False)
    assert (ru["mode"], ru["vlan"], ru["state"], "vlans" in ru) == ("access", 100, "down", False)


def test_down_removes_containers_then_fabric():
    rt, nd = FakeRuntime(), FakeNetd()
    report = reconcile.down("two-node-vlan", rt, nd)
    assert rt.calls == ["remove two-node-vlan"]
    assert [r["op"] for r in nd.requests] == ["teardown"]
    assert report.containers_removed == 3 and report.links_deleted == ["rl-a", "rlbr-x"]


def test_init_wraps_command_and_waits_for_the_nodes_ifaces(two_node, tmp_path):
    init = tmp_path / "ranlab-init"
    init.write_bytes(b"")
    rt = FakeRuntime()
    reconcile.up(two_node, rt, FakeNetd(), init_binary=init)
    a = rt.specs[0]
    assert a.entrypoint == ("/ranlab/init",)
    assert a.command == ("-w", "eth1", "--", "sleep", "infinity")
    assert a.mounts == ((str(init), "/ranlab/init"),)


def test_init_uses_image_command_when_node_has_none(tmp_path):
    from ranlab_controller.lab import parse

    lab = parse(
        json.dumps(
            {
                "schemaVersion": "0.1",
                "name": "x",
                "switches": [{"name": "sw0"}],
                "nodes": [{"name": "web", "image": "nginx:1"}],
                "links": [
                    {"node": "web", "iface": "fh0", "switch": "sw0", "mode": "access", "vlan": 5}
                ],
            }
        )
    )
    rt = FakeRuntime()
    reconcile.up(lab, rt, FakeNetd(), init_binary=tmp_path / "init")
    assert "inspect nginx:1" in rt.calls
    assert rt.specs[0].command == ("-w", "fh0", "--", "/docker-entrypoint.sh", "serve")


def test_protocol_schema_is_valid():
    Draft202012Validator.check_schema(json.loads((ROOT / "proto/netd.schema.json").read_text()))


def test_wrap_command():
    assert wrap_command([], ("true",)) == ("--", "true")
    assert wrap_command(["fh0", "mp0"], ("a", "b")) == ("-w", "fh0", "-w", "mp0", "--", "a", "b")


def test_init_binary_path_is_made_absolute(monkeypatch, tmp_path):
    from ranlab_controller.runtime import init

    static = ROOT / "build/init-static/ranlab-init"
    if not static.exists():
        pytest.skip("make init-static first")
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("RANLAB_INIT_BINARY", "build/init-static/ranlab-init")
    found = init.find_init_binary()
    assert found is not None and found.is_absolute()


def test_init_can_be_turned_off(monkeypatch, tmp_path):
    from ranlab_controller.runtime import init

    fake_static = tmp_path / "ranlab-init"  # where the repo build would be found
    fake_static.write_bytes(b"")
    monkeypatch.setattr(init, "_CANDIDATES", (fake_static,))
    monkeypatch.setattr(init, "is_static_elf", lambda p: True)
    monkeypatch.delenv("RANLAB_INIT_BINARY", raising=False)
    assert init.find_init_binary() == fake_static.resolve()
    monkeypatch.setenv("RANLAB_INIT_BINARY", "off")
    assert init.find_init_binary() is None


def test_dynamic_init_binary_is_refused(monkeypatch):
    from ranlab_controller.runtime import init

    monkeypatch.setenv("RANLAB_INIT_BINARY", shutil.which("sh") or "/bin/sh")
    with pytest.raises(init.InitBinaryError, match="dynamically linked"):
        init.find_init_binary()


def test_static_elf_detection():
    sh = shutil.which("sh")
    assert sh is not None
    assert is_static_elf(Path(sh)) is False  # the host's sh is dynamically linked
    static = ROOT / "build/init-static/ranlab-init"
    if static.exists():
        assert is_static_elf(static) is True
    not_elf = ROOT / "README.md"
    assert is_static_elf(not_elf) is False


def test_impairments_are_applied_and_removed_with_the_lab_file(trunk_lab):
    """fh-smoke impairs ru1:fh0 (50 µs ± 5 µs; zero loss is left out). Every
    other port is asked for *no* impairment, so one removed from the file is
    removed from the port on the next up."""
    from ranlab_controller.lab.models import Impairment

    fh = load(ROOT / "examples/labs/fh-smoke.json")
    ru = next(li for li in fh.links if li.id == "ru1:fh0")
    du = next(li for li in fh.links if li.id == "du1:fh0")
    assert reconcile.impairment_args(fh, ru) == {
        "lab": "fh-smoke", "node": "ru1", "iface": "fh0", "delay_us": 50, "jitter_us": 5,
    }  # fmt: skip
    assert reconcile.impairment_args(fh, du) == {"lab": "fh-smoke", "node": "du1", "iface": "fh0"}

    lab = trunk_lab.model_copy(
        update={"impairments": [Impairment(node="ru", iface="fh0", delay_us=50, loss_pct=0.5)]}
    )
    nd, rt = FakeNetd(), FakeRuntime()
    report = reconcile.up(lab, rt, nd)
    assert "impairment ru:fh0" in report.changed
    assert nd.impairments["imp/ru/fh0"] == {"delay_us": 50, "loss_pct": 0.5}
    assert nd.impairments["imp/du/fh0"] == {}
    report = reconcile.up(lab, rt, nd)  # unchanged: nothing to do
    assert not [c for c in report.changed if c.startswith("impairment")]

    report = reconcile.up(trunk_lab, rt, nd)  # the same lab without its impairment
    assert [c for c in report.changed if c.startswith("impairment")] == ["impairment ru:fh0"]
    assert nd.impairments["imp/ru/fh0"] == {}

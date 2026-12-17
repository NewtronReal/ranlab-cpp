"""ranlab-api over HTTP (FastAPI TestClient), with fake Docker and netd."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from fakes import FakeNetd, FakeRuntime
from fastapi.testclient import TestClient
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.service import MemoryStore
from ranlab_controller.lab import parse

ROOT = Path(__file__).resolve().parents[2]
LAB = (ROOT / "examples/labs/two-node-vlan.json").read_bytes()
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def env():
    rt, nd = FakeRuntime(), FakeNetd()
    service = LabService(MemoryStore(), lambda: rt, nd.session)
    return TestClient(create_app(service)), rt, nd


def create(client: TestClient, body: bytes = LAB):
    return client.post("/api/v1/labs", content=body, headers=JSON)


def test_create_get_list(env):
    client, _, _ = env
    r = create(client)
    assert r.status_code == 201
    assert r.headers["location"] == "/api/v1/labs/two-node-vlan"
    assert r.json()["status"] == "defined" and r.json()["nodes"] == 3
    detail = client.get("/api/v1/labs/two-node-vlan").json()
    # Stored normalized: defaults are filled in, so clients never need to know them.
    assert detail["definition"] == parse(LAB).model_dump(by_alias=True, exclude_none=True)
    assert detail["definition"]["switches"] == [{"name": "sw0", "driver": "linux-bridge"}]
    assert [s["name"] for s in client.get("/api/v1/labs").json()] == ["two-node-vlan"]


def test_errors_are_problem_json(env):
    client, _, _ = env
    create(client)
    r = create(client)
    assert r.status_code == 409
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json() == {
        "type": "about:blank",
        "title": "Conflict",
        "status": 409,
        "detail": "a lab named 'two-node-vlan' already exists",
    }
    assert client.get("/api/v1/labs/nope").status_code == 404
    assert client.get("/api/v1/nothing-here").headers["content-type"] == "application/problem+json"


def test_invalid_lab_lists_problems(env):
    client, _, _ = env
    bad = json.loads(LAB)
    bad["links"][0]["vlan"] = 5000
    bad["links"][1]["node"] = "ghost"
    r = create(client, json.dumps(bad).encode())
    assert r.status_code == 422
    paths = {p["path"] for p in r.json()["problems"]}
    assert any("vlan" in p for p in paths), paths


def test_request_hygiene(env):
    client, _, _ = env
    assert (
        client.post("/api/v1/labs", content=LAB, headers={"Content-Type": "text/plain"}).status_code
        == 415
    )
    assert create(client, b"{" + b" " * (1 << 20) + b"}").status_code == 413
    assert create(client, b"{not json").status_code == 422
    assert client.get("/api/v1/labs/Bad_Name").status_code == 422


def test_deploy_is_idempotent_and_topology_reflects_it(env):
    client, _, _ = env
    create(client)
    r = client.post("/api/v1/labs/two-node-vlan/deploy")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "deployed"
    assert [c["node"] for c in body["containers"]] == ["a", "b", "c"]
    assert len(body["changed"]) == 4
    again = client.post("/api/v1/labs/two-node-vlan/deploy").json()
    assert again["changed"] == []

    topo = client.get("/api/v1/labs/two-node-vlan/topology").json()
    assert topo["warnings"] == []
    assert all(n["container"]["running"] for n in topo["nodes"])
    assert topo["switches"][0]["present"]
    assert all(link["present"] and link["up"] for link in topo["links"])


def test_destroy_then_delete(env):
    client, rt, nd = env
    create(client)
    client.post("/api/v1/labs/two-node-vlan/deploy")
    assert client.delete("/api/v1/labs/two-node-vlan").status_code == 409  # still deployed
    r = client.post("/api/v1/labs/two-node-vlan/destroy")
    assert r.json() == {
        "lab": "two-node-vlan",
        "status": "defined",
        "containers_removed": 3,
        "links_deleted": ["rlbr-sw0", "rlaeth1", "rlbeth1", "rlceth1"],
    }
    assert nd.links == {} and rt.list_lab("two-node-vlan") == []
    assert client.delete("/api/v1/labs/two-node-vlan").status_code == 204
    assert client.get("/api/v1/labs/two-node-vlan").status_code == 404


def test_netd_down_is_503_and_marks_lab_failed(env):
    client, _, nd = env
    create(client)
    nd.available = False
    r = client.post("/api/v1/labs/two-node-vlan/deploy")
    assert r.status_code == 503
    assert "is ranlab-netd running" in r.json()["detail"]
    lab = client.get("/api/v1/labs/two-node-vlan").json()
    assert lab["status"] == "failed" and "ranlab-netd" in lab["error"]
    topo = client.get("/api/v1/labs/two-node-vlan/topology").json()
    assert any(w.startswith("netd:") for w in topo["warnings"])


def test_netd_refusal_is_502_with_code(env):
    client, _, nd = env
    create(client)
    nd.fail_ports_with = "EPERM"
    r = client.post("/api/v1/labs/two-node-vlan/deploy")
    assert r.status_code == 502 and r.json()["code"] == "EPERM"


def test_concurrent_operations_on_one_lab_conflict(env):
    client, _, nd = env
    create(client)
    nd.block = threading.Event()
    first: dict = {}
    t = threading.Thread(
        target=lambda: first.update(r=client.post("/api/v1/labs/two-node-vlan/deploy"))
    )
    t.start()
    assert nd.entered.wait(5)  # the first deploy is inside netd now
    r = client.post("/api/v1/labs/two-node-vlan/destroy")
    assert r.status_code == 409 and "busy" in r.json()["detail"]
    nd.block.set()
    t.join(5)
    assert first["r"].status_code == 200


def test_events_endpoint_shows_the_lifecycle():
    from ranlab_controller.api.events import EventBus
    from ranlab_controller.store import Database, EventLog

    rt, nd = FakeRuntime(), FakeNetd()
    b = EventBus(EventLog(Database(":memory:")))
    client = TestClient(
        create_app(LabService(MemoryStore(), lambda: rt, nd.session, events=b), bus=b)
    )
    create(client)
    client.post("/api/v1/labs/two-node-vlan/deploy")
    page = client.get("/api/v1/events", params={"topic": "lab.status"}).json()
    assert [e["data"]["status"] for e in page["events"]] == ["defined", "deploying", "deployed"]
    assert page["last_seq"] == 6  # 3 lab.status + 3 node.status
    later = client.get("/api/v1/events", params={"after": 4}).json()["events"]
    assert [e["seq"] for e in later] == [5, 6]
    assert set(later[0]) == {"seq", "ts", "topic", "lab", "node", "data"}
    assert later[0]["ts"].endswith("Z")
    assert client.get("/api/v1/events", params={"limit": 0}).status_code == 422


def test_health_without_wiring(env):
    client, _, _ = env
    assert client.get("/api/v1/health").json()["status"] == "ok"


def test_openapi_file_is_current():
    import subprocess
    import sys

    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts/export-openapi.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr


def test_port_stats_endpoint_and_events():
    from ranlab_controller.api.events import EventBus
    from ranlab_controller.portstats import PortStatsPoller
    from ranlab_controller.store import Database, EventLog

    rt, nd = FakeRuntime(), FakeNetd()
    bus = EventBus(EventLog(Database(":memory:")))
    service = LabService(MemoryStore(), lambda: rt, nd.session, events=bus)
    ticks = iter(range(100, 200))
    ports = PortStatsPoller(nd.session, bus, clock=lambda: float(next(ticks)))
    client = TestClient(create_app(service, bus=bus, ports=ports))
    create(client)
    assert client.get("/api/v1/labs/two-node-vlan/ports").json() == []
    assert client.get("/api/v1/labs/nope/ports").status_code == 404
    client.post("/api/v1/labs/two-node-vlan/deploy")  # captures every port

    ports.poll_once()
    nd.stats["ranlab:two-node-vlan/a/eth1"] = {
        "packets": 50, "bytes": 6000, "vlans": {"0": {"packets": 50, "bytes": 6000}},
    }  # fmt: skip
    ports.poll_once()  # one (fake) second later
    body = client.get("/api/v1/labs/two-node-vlan/ports").json()
    assert [(p["node"], p["iface"]) for p in body] == [("a", "eth1"), ("b", "eth1"), ("c", "eth1")]
    assert (body[0]["pps"], body[0]["bps"]) == (50.0, 48_000.0)
    events = bus.log.after(0, topics=["port.stats"])
    # 3 ports published once each, then only a's changed.
    assert [e.node for e in events] == ["a", "b", "c", "a"]
    assert events[-1].data["iface"] == "eth1" and events[-1].data["pps"] == 50.0


def test_pcap_download_and_packet_list(env):
    import os

    from pcapgen import eth, ipv4, packet, section
    from ranlab_controller.capture import read_packets

    client, _, nd = env
    create(client)
    base = "/api/v1/labs/two-node-vlan/nodes/a/ports/eth1"
    r = client.get(base + "/pcap")
    assert r.status_code == 409 and "deployed" in r.json()["detail"]
    client.post("/api/v1/labs/two-node-vlan/deploy")
    ping = eth(0x0800, ipv4(1, bytes([8, 0]) + b"\0" * 6))
    seg1 = section("rlaaa") + b"".join(packet(ping, i, 1) for i in range(3))
    seg2 = section("rlaaa") + packet(eth(0x0806, b"\0" * 28), 9, 2)
    nd.pcap["ranlab:two-node-vlan/a/eth1"] = [seg1, seg2]

    r = client.get(base + "/pcap")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/x-pcapng"
    assert 'filename="two-node-vlan-a-eth1.pcapng"' in r.headers["content-disposition"]
    assert r.content == seg1 + seg2  # two sections, one file; nothing past `size`
    assert len(list(read_packets(r.content))) == 4

    body = client.get(base + "/packets", params={"limit": 2}).json()
    assert body["total"] == 4
    assert [p["index"] for p in body["packets"]] == [2, 3]  # the newest, oldest first
    assert body["packets"][0]["direction"] == "from_node"
    assert body["packets"][0]["info"] == "10.0.0.1 → 10.0.0.2 echo request"
    assert body["packets"][1]["direction"] == "to_node"
    assert body["packets"][1]["protocol"] == "ARP"

    # Every descriptor was closed after use. (The number may already be reused by a
    # later open, so compare the inode, not just "does fstat fail".)
    for fd, ino in nd.open_fds:
        try:
            still_ours = os.fstat(fd).st_ino == ino
        except OSError:
            still_ours = False
        assert not still_ours, f"fd {fd} leaked"

    assert client.get("/api/v1/labs/two-node-vlan/nodes/a/ports/eth9/pcap").status_code == 404
    assert client.get(base + "/packets", params={"limit": 0}).status_code == 422
    nd.pcap["ranlab:two-node-vlan/a/eth1"] = [b"not a pcapng file at all"]
    assert client.get(base + "/packets").status_code == 502


def test_decode_endpoint(env, monkeypatch):
    import shutil

    from pcapgen import eth, packet, section

    if shutil.which("tshark") is None:
        pytest.skip("tshark not installed")
    client, _, nd = env
    create(client)
    client.post("/api/v1/labs/two-node-vlan/deploy")
    ptp = bytearray(64)
    ptp[0], ptp[1], ptp[2:4], ptp[4] = 0x0B, 0x02, (64).to_bytes(2, "big"), 24
    frames = [eth(0x0806, b"\0" * 28), eth(0x88F7, bytes(ptp)), eth(0x0806, b"\0" * 28)]
    seg = section("rlaaa") + b"".join(packet(f, i) for i, f in enumerate(frames))
    nd.pcap["ranlab:two-node-vlan/a/eth1"] = [seg]
    base = "/api/v1/labs/two-node-vlan/nodes/a/ports/eth1/decode"

    body = client.get(base).json()
    assert body["total"] == 3 and [f["index"] for f in body["frames"]] == [0, 1, 2]
    one = client.get(base, params={"index": 1}).json()["frames"]
    assert one[0]["layers"]["ptp"]["ptp_ptp_v2_messagetype"] == "11"
    only_ptp = client.get(base, params={"filter": "ptp"}).json()["frames"]
    assert [f["index"] for f in only_ptp] == [1]
    assert [f["index"] for f in client.get(base, params={"last": 1}).json()["frames"]] == [2]

    bad = client.get(base, params={"filter": "ptp.nope == 1"})
    assert bad.status_code == 422 and "invalid display filter" in bad.json()["detail"]
    assert client.get(base, params={"index": 3}).status_code == 404
    assert client.get(base, params={"last": 201}).status_code == 422
    monkeypatch.setenv("RANLAB_TSHARK", "/nonexistent/tshark")
    assert client.get(base).status_code == 503


def test_decodes_are_limited_to_a_few_at_once(env, monkeypatch):
    """Each decode is a tshark process: past DECODE_SLOTS running, answer 429 at
    once (with Retry-After) instead of queueing; a finished decode frees its slot."""
    import threading
    import time

    from pcapgen import eth, packet, section
    from ranlab_controller.api import app as app_module

    client, _, nd = env
    create(client)
    client.post("/api/v1/labs/two-node-vlan/deploy")
    nd.pcap["ranlab:two-node-vlan/a/eth1"] = [section("rlaaa") + packet(eth(0x0806, b"\0" * 28), 0)]
    base = "/api/v1/labs/two-node-vlan/nodes/a/ports/eth1/decode"

    release, inside = threading.Event(), threading.Semaphore(0)

    def slow_decode(*args):
        inside.release()
        release.wait(10)
        return {"total": 1, "frames": []}

    monkeypatch.setattr(app_module, "_decode", slow_decode)
    codes: list[int] = []
    busy = [
        threading.Thread(target=lambda: codes.append(client.get(base).status_code))
        for _ in range(app_module.DECODE_SLOTS)
    ]
    for t in busy:
        t.start()
    for _ in busy:
        assert inside.acquire(timeout=5)  # every slot is taken, inside "tshark"
    started = time.monotonic()
    third = client.get(base)
    assert time.monotonic() - started < 1.0  # refused at once, not after waiting in line
    assert third.status_code == 429 and third.headers["retry-after"] == "1"
    assert "already running" in third.json()["detail"]
    release.set()
    for t in busy:
        t.join(5)
    assert codes == [200] * app_module.DECODE_SLOTS
    assert client.get(base).status_code == 200  # the slots were given back

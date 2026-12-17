"""PATCH /api/v1/labs/{lab}/links/{link}: runtime changes to one link."""

from __future__ import annotations

from pathlib import Path

from fakes import FakeNetd, FakeRuntime
from fastapi.testclient import TestClient
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.events import EventBus
from ranlab_controller.api.service import MemoryStore
from ranlab_controller.store import Database, EventLog

ROOT = Path(__file__).resolve().parents[2]
LAB = (ROOT / "examples/labs/two-node-vlan.json").read_bytes()
URL = "/api/v1/labs/two-node-vlan/links/c:eth1"


def make():
    rt, nd = FakeRuntime(), FakeNetd()
    bus = EventBus(EventLog(Database(":memory:")))
    service = LabService(MemoryStore(), lambda: rt, nd.session, events=bus)
    client = TestClient(create_app(service, bus=bus))
    assert (
        client.post(
            "/api/v1/labs", content=LAB, headers={"Content-Type": "application/json"}
        ).status_code
        == 201
    )
    return client, rt, nd, bus


def port_requests(nd: FakeNetd) -> list[dict]:
    return [r for r in nd.requests if r["op"] in ("ensure_port", "ensure_impairment")]


def test_defined_lab_changes_only_its_definition():
    client, _, nd, bus = make()
    r = client.patch(URL, json={"vlan": 100})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["link"] == {"node": "c", "iface": "eth1", "switch": "sw0", "mode": "access",
                            "vlan": 100, "mtu": 1500, "state": "up"}  # fmt: skip
    assert (body["applied"], body["changed"], body["impairment"]) == (False, False, None)
    assert nd.requests == []  # not deployed: netd isn't asked
    topo = client.get("/api/v1/labs/two-node-vlan/topology").json()
    assert next(li for li in topo["links"] if li["id"] == "c:eth1")["vlan"] == 100
    ev = bus.log.after(0, topics=["link.changed"])[-1]
    assert (ev.node, ev.data["link"], ev.data["patch"]) == ("c", "c:eth1", {"vlan": 100})


def test_deployed_lab_moves_the_port_live_and_only_that_port():
    client, _, nd, _ = make()
    assert client.post("/api/v1/labs/two-node-vlan/deploy").status_code == 200
    nd.requests.clear()

    # Move c from VLAN 200 into a and b's VLAN 100: the Phase 1 ping would now work.
    r = client.patch(URL, json={"vlan": 100}).json()
    assert (r["applied"], r["changed"]) == (True, True)
    reqs = port_requests(nd)
    assert [x["op"] for x in reqs] == ["ensure_port", "ensure_impairment"]
    assert {(x["args"]["node"], x["args"]["iface"]) for x in reqs} == {("c", "eth1")}
    assert reqs[0]["args"]["vlan"] == 100 and reqs[0]["args"]["mode"] == "access"
    again = client.patch(URL, json={"vlan": 100}).json()  # the same again: nothing to do
    assert (again["applied"], again["changed"]) == (True, False)

    # Down, a trunk, and an impairment; then the impairment removed.
    assert client.patch(URL, json={"state": "down"}).json()["link"]["state"] == "down"
    r = client.patch(URL, json={"mode": "trunk", "vlans": [100, 200]}).json()
    assert r["link"]["vlans"] == [100, 200] and "vlan" not in r["link"]
    r = client.patch(URL, json={"impairment": {"delayUs": 500, "lossPct": 1.5}}).json()
    assert r["impairment"] == {"delayUs": 500, "lossPct": 1.5} and r["changed"] is True
    assert nd.impairments["ranlab:two-node-vlan/c/eth1"] == {"delay_us": 500, "loss_pct": 1.5}
    r = client.patch(URL, json={"impairment": None}).json()
    assert r["impairment"] is None and r["changed"] is True
    assert "ranlab:two-node-vlan/c/eth1" not in nd.impairments
    # Stored: a redeploy keeps every change.
    lab = client.get("/api/v1/labs/two-node-vlan").json()
    link = next(li for li in lab["definition"]["links"] if li["node"] == "c")
    assert (link["mode"], link["vlans"], link["state"]) == ("trunk", [100, 200], "down")


def test_changes_are_checked_like_a_new_lab_file():
    client, _, nd, _ = make()
    bad = client.patch(URL, json={"switch": "nope"})
    assert bad.status_code == 422
    assert any("nope" in p["message"] for p in bad.json()["problems"]), bad.json()
    bad = client.patch(URL, json={"mode": "trunk"})  # a trunk needs vlans
    assert bad.status_code == 422 and bad.json()["problems"]
    assert client.patch(URL, json={"vlan": 4095}).status_code == 422
    assert client.patch(URL, json={"impairment": {"lossPct": 101}}).status_code == 422
    assert client.patch(URL, json={"colour": "red"}).status_code == 422
    assert client.patch(URL, json={}).status_code == 422
    assert (
        client.patch("/api/v1/labs/two-node-vlan/links/z:eth9", json={"vlan": 1}).status_code == 404
    )
    assert (
        client.patch("/api/v1/labs/two-node-vlan/links/no-colon", json={"vlan": 1}).status_code
        == 422
    )
    # Nothing was stored by the refused changes.
    lab = client.get("/api/v1/labs/two-node-vlan").json()
    assert next(li for li in lab["definition"]["links"] if li["node"] == "c")["vlan"] == 200
    assert nd.requests == []


def test_a_stopped_node_is_a_conflict():
    client, rt, _, _ = make()
    client.post("/api/v1/labs/two-node-vlan/deploy")
    rt.containers["two-node-vlan"].pop("c")
    r = client.patch(URL, json={"state": "down"})
    assert r.status_code == 409 and "not running" in r.json()["detail"]

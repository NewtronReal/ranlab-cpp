"""Inspectors and actions end to end: HTTP -> API -> agent hub -> SDK -> back."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
import ranlab
from fakes import FakeNetd, FakeRuntime
from fastapi.testclient import TestClient
from ranlab_controller.agenthub import AgentHub
from ranlab_controller.agenthub import hub as hubmod
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.events import EventBus
from ranlab_controller.api.service import MemoryStore
from ranlab_controller.lab import parse
from ranlab_controller.packages.store import PackageStore
from ranlab_controller.store import Database, EventLog

LAB = {
    "schemaVersion": "0.1",
    "name": "lab",
    "switches": [{"name": "sw"}],
    "nodes": [
        {"name": "ru1", "package": "dummy-oru@1.2.0"},
        {"name": "du1", "image": "alpine:3.20", "command": ["sleep", "1"]},
    ],
}
URL = "/api/v1/labs/lab/nodes/ru1"


class World:
    def __init__(self, tmp: Path) -> None:
        db = Database(":memory:")
        self.bus = EventBus(EventLog(db))
        self.hub = AgentHub(self.bus, tmp / "agents")
        self.hub.start()
        self.packages = PackageStore(db, tmp / "pkgs")
        service = LabService(MemoryStore(), FakeRuntime, FakeNetd().session, events=self.bus)
        service.create(parse(json.dumps(LAB)))
        self.client = TestClient(
            create_app(service, bus=self.bus, packages=self.packages, agents=self.hub)
        )
        self.hub.open_node("lab", "ru1")
        self.node = ranlab.connect(str(self.hub.socket_path("lab", "ru1")))
        assert self.node.wait_connected(5)
        self.carrier = {"cc": 0, "resets": 0}
        self.release = threading.Event()
        self.slow_running = threading.Event()

        @self.node.inspector("carrier", ui="kv", description="Carrier state")
        def carrier():
            return dict(self.carrier)

        @self.node.inspector("sections", ui="table", output_schema={"type": "array"})
        def sections():
            return [{"section": i, "prb_start": i * 12, "num_prb": 12} for i in range(3)]

        @self.node.action(
            "reset_carrier",
            input_schema={
                "type": "object",
                "properties": {"cc": {"type": "integer", "minimum": 0, "maximum": 7}},
                "additionalProperties": False,
            },
        )
        def reset_carrier(args):
            self.carrier["cc"] = args.get("cc", 0)
            self.carrier["resets"] += 1
            return {"ok": True}

        @self.node.inspector("broken")
        def broken():
            raise RuntimeError("PRB table is locked")

        @self.node.inspector("not_json")
        def not_json():
            return {1, 2}

        @self.node.inspector("slow")
        def slow():
            self.slow_running.set()
            self.release.wait(5)
            return "late"

        self.wait_registered(6)

    def wait_registered(self, n: int) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            s = self.hub.session("lab", "ru1")
            if s is not None and len(s.inspectors) + len(s.actions) >= n:
                return
            time.sleep(0.01)
        raise AssertionError("registrations didn't arrive")

    def invoke(self, kind: str, name: str, **kw):
        return self.client.post(f"{URL}/invoke", json={"kind": kind, "name": name, **kw})

    def close(self) -> None:
        self.release.set()
        self.node.close()
        self.hub.stop()


@pytest.fixture
def w(tmp_path: Path):
    world = World(tmp_path)
    yield world
    world.close()


def test_invoke_an_inspector_returns_its_json(w: World):
    r = w.invoke("inspector", "sections")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "lab": "lab",
        "node": "ru1",
        "kind": "inspector",
        "name": "sections",
        "result": [{"section": i, "prb_start": i * 12, "num_prb": 12} for i in range(3)],
    }


def test_actions_change_state_and_args_are_checked_first(w: World):
    assert w.invoke("action", "reset_carrier", args={"cc": 3}).json()["result"] == {"ok": True}
    assert w.invoke("inspector", "carrier").json()["result"] == {"cc": 3, "resets": 1}
    r = w.invoke("action", "reset_carrier", args={"cc": 9, "force": True})
    assert r.status_code == 422
    paths = sorted(p["path"] for p in r.json()["problems"])
    assert paths == ["/", "/cc"]  # additionalProperties at the root, maximum at /cc
    assert w.carrier["resets"] == 1  # the node never saw the bad call
    assert w.invoke("inspector", "carrier", args={"x": 1}).status_code == 422


def test_failures_map_to_http_statuses(w: World):
    r = w.invoke("inspector", "broken")
    assert r.status_code == 502 and "RuntimeError: PRB table is locked" in r.json()["detail"]
    r = w.invoke("inspector", "not_json")
    assert r.status_code == 502 and "not JSON serializable" in r.json()["detail"]
    r = w.invoke("inspector", "nope")
    assert r.status_code == 404 and "registered: broken, carrier" in r.json()["detail"]
    assert w.invoke("action", "carrier").status_code == 404  # an inspector, not an action
    r = w.client.post("/api/v1/labs/lab/nodes/du1/invoke", json={"kind": "inspector", "name": "x"})
    assert r.status_code == 409 and "no SDK connection" in r.json()["detail"]
    r = w.client.post("/api/v1/labs/lab/nodes/zz/invoke", json={"kind": "inspector", "name": "x"})
    assert r.status_code == 404
    assert w.invoke("teleport", "x").status_code == 422


def test_timeout_then_the_late_answer_is_ignored(w: World):
    r = w.invoke("inspector", "slow", timeout=0.3)
    assert r.status_code == 504 and "within 0.3 s" in r.json()["detail"]
    w.release.set()  # the node answers now, too late; nobody is waiting
    time.sleep(0.2)
    assert w.invoke("inspector", "carrier").status_code == 200  # the session is fine


def test_too_many_calls_in_flight(w: World, monkeypatch):
    monkeypatch.setattr(hubmod, "MAX_PENDING", 1)
    first: dict = {}
    t = threading.Thread(target=lambda: first.update(r=w.invoke("inspector", "slow", timeout=5)))
    t.start()
    # Probe only once the slow call occupies the slot. (Probing earlier raced: a probe
    # could take the slot first, and the *slow* call got the 429.)
    assert w.slow_running.wait(5)
    r = w.invoke("inspector", "carrier")
    assert r.status_code == 429 and "1 calls in flight" in r.json()["detail"]
    w.release.set()
    t.join(5)
    assert first["r"].status_code == 200 and first["r"].json()["result"] == "late"


def test_a_disconnect_fails_the_waiting_call(w: World):
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(r=w.invoke("inspector", "slow", timeout=5)))
    t.start()
    assert w.slow_running.wait(5)
    w.hub.close_lab("lab")
    t.join(5)
    assert out["r"].status_code == 409 and "disconnected" in out["r"].json()["detail"]


def test_calls_are_logged_on_the_node_timeline(w: World):
    w.invoke("inspector", "carrier")
    w.invoke("inspector", "broken")
    events = w.client.get("/api/v1/events?topic=node.invoke&node=ru1").json()["events"]
    assert [(e["data"]["name"], e["data"]["outcome"]) for e in events] == [
        ("carrier", "ok"),
        ("broken", "failed"),
    ]
    assert all(e["data"]["ms"] >= 0 for e in events)


def test_catalog_merges_the_manifest_and_the_sdk(w: World):
    from ranlab_controller.packages.build import build_package

    w.packages.import_bytes(
        build_package(Path(__file__).parents[2] / "examples/nodes/dummy-oru")[0]
    )
    cat = w.client.get(f"{URL}/apis").json()
    apis = {(e["source"], e["kind"], e["name"]) for e in cat}
    assert ("manifest", "api", "m-plane") in apis and ("manifest", "api", "debug") in apis
    assert ("sdk", "inspector", "sections") in apis and ("sdk", "action", "reset_carrier") in apis
    sections = next(e for e in cat if e["name"] == "sections")
    assert sections["ui"] == "table" and sections["outputSchema"] == {"type": "array"}
    carrier = next(e for e in cat if e["name"] == "carrier")
    assert carrier["description"] == "Carrier state"
    m_plane = next(e for e in cat if e["name"] == "m-plane")
    assert (m_plane["protocol"], m_plane["port"]) == ("netconf", 830)
    assert w.client.get("/api/v1/labs/lab/nodes/du1/apis").json() == []


def test_registrations_survive_a_hub_restart(w: World, tmp_path: Path):
    w.hub.stop()
    hub2 = AgentHub(w.bus, w.hub.directory)
    hub2.start()
    try:
        hub2.open_node("lab", "ru1")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            s = hub2.session("lab", "ru1")
            if s is not None and len(s.inspectors) == 5:
                break
            time.sleep(0.05)
        assert hub2.invoke("lab", "ru1", "inspector", "carrier") == {"cc": 0, "resets": 0}
    finally:
        hub2.stop()


def test_late_registration_is_sent_at_once(w: World):
    @w.node.inspector("added_later")
    def added_later():
        return 1

    w.wait_registered(7)
    assert w.invoke("inspector", "added_later").json()["result"] == 1

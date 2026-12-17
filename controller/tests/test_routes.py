"""Stream routes: lab.json streams[] deliver one node's events to another node."""

from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path

import pytest
import ranlab
from fakes import FakeNetd, FakeRuntime
from ranlab_controller import reconcile
from ranlab_controller.agenthub import AgentHub
from ranlab_controller.agenthub import routes as routesmod
from ranlab_controller.api.events import EventBus
from ranlab_controller.lab import parse
from ranlab_controller.packages.images import ResolvedPackage
from ranlab_controller.store import Database, EventLog

LAB = {
    "schemaVersion": "0.1",
    "name": "lab",
    "switches": [{"name": "sw"}],
    "nodes": [{"name": n, "image": "alpine:3.20", "command": ["x"]} for n in ("ru1", "du1", "smo")],
    "streams": [
        {
            "name": "ru-alarms-to-smo",
            "from": {"nodes": ["ru1"], "topics": ["node.log", "node.stage"]},
            "filter": {"minLevel": "warn"},
            "to": {"node": "smo"},
        }
    ],
}


class Inbox:
    def __init__(self) -> None:
        self.events: list[ranlab.Event] = []
        self.lock = threading.Lock()

    def __call__(self, ev: ranlab.Event) -> None:
        with self.lock:
            self.events.append(ev)

    def wait(self, n: int, timeout: float = 10) -> list[ranlab.Event]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.events) >= n:
                    return list(self.events)
            time.sleep(0.01)
        raise AssertionError(f"expected {n} deliveries, got {self.events}")


class World:
    def __init__(self, tmp: Path, lab: dict | None = None) -> None:
        self.bus = EventBus(EventLog(Database(":memory:")))
        self.hub = AgentHub(self.bus, tmp / "agents")
        self.hub.start()
        self.lab = parse(json.dumps(lab or LAB))
        for n in self.lab.nodes:
            self.hub.open_node("lab", n.name, "debug")
        self.hub.set_routes("lab", self.lab.streams)
        self.nodes: list[ranlab.Node] = []

    def connect(self, name: str, inbox: Inbox | None = None) -> ranlab.Node:
        n = ranlab.connect(str(self.hub.socket_path("lab", name)))
        if inbox is not None:
            n.on_event()(inbox)
        assert n.wait_connected(5)
        self.nodes.append(n)
        return n

    def close(self) -> None:
        for n in self.nodes:
            n.close()
        self.hub.stop()


@pytest.fixture
def w(tmp_path: Path):
    world = World(tmp_path)
    yield world
    world.close()


def test_smo_receives_ru1_warn_and_error_logs_live(w: World):
    """The Phase 21b gate."""
    inbox = Inbox()
    smo = w.connect("smo", inbox)
    assert smo.routes == [
        {
            "name": "ru-alarms-to-smo",
            "from": ["ru1"],
            "topics": ["node.log", "node.stage"],
            "minLevel": "warn",
            "maxRatePerSec": 200,
        }
    ]
    ru1, du1 = w.connect("ru1"), w.connect("du1")
    ru1.log.info("PRACH ok")  # below minLevel
    ru1.log.warn("PRACH late", slot=3)
    du1.log.error("not routed: du1 isn't in from.nodes")
    ru1.metric("not_routed", 1)  # topic not in the route
    ru1.log.error("carrier lost")
    ru1.stage("carrier-active", "failed")  # node.stage passes (minLevel is for logs)
    got = inbox.wait(3)
    assert [(e.node, e.topic, e.data.get("message") or e.data.get("name")) for e in got] == [
        ("ru1", "node.log", "PRACH late"),
        ("ru1", "node.log", "carrier lost"),
        ("ru1", "node.stage", "carrier-active"),
    ]
    assert got[0].data["fields"] == {"slot": 3} and got[0].route == "ru-alarms-to-smo"
    assert [e.seq for e in got] == sorted(e.seq for e in got)
    time.sleep(0.2)
    assert len(inbox.events) == 3


def test_rate_limit_spreads_deliveries(tmp_path: Path):
    lab = copy.deepcopy(LAB)
    lab["streams"][0]["maxRatePerSec"] = 20
    lab["streams"][0].pop("filter")
    w = World(tmp_path, lab)
    try:
        inbox = Inbox()
        w.connect("smo", inbox)
        ru1 = w.connect("ru1")
        start = time.monotonic()
        for i in range(50):
            ru1.log.info(f"m{i}")
        got = inbox.wait(50, timeout=15)
        took = time.monotonic() - start
        # 20 go at once (the bucket starts full), the other 30 at 20/s: about 1.5 s.
        assert took >= 1.2, took
        assert [e.data["message"] for e in got] == [f"m{i}" for i in range(50)]
    finally:
        w.close()


def test_absent_consumer_drops_oldest_and_reports(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(routesmod, "ROUTE_QUEUE", 10)
    monkeypatch.setattr(routesmod, "DROP_REPORT_INTERVAL", 0.1)
    w = World(tmp_path)
    try:
        ru1 = w.connect("ru1")
        for i in range(30):
            ru1.log.warn(f"w{i}")
        ru1.flush()
        deadline = time.monotonic() + 5
        drops: list = []
        while time.monotonic() < deadline and sum(drops) < 20:
            drops = [e.data["drops"] for e in w.bus.log.after(0, topics=["stream.drops"])]
            time.sleep(0.05)
        assert sum(drops) == 20
        inbox = Inbox()
        w.connect("smo", inbox)  # arrives late: gets the newest 10
        got = inbox.wait(10)
        assert [e.data["message"] for e in got] == [f"w{i}" for i in range(20, 30)]
        time.sleep(0.3)
        drops = [e.data["drops"] for e in w.bus.log.after(0, topics=["stream.drops"])]
        assert sum(drops) == 20  # replaying on connect didn't count the same loss again
    finally:
        w.close()


def test_consumer_restart_resumes_after_its_last_ack(w: World):
    inbox = Inbox()
    smo = w.connect("smo", inbox)
    ru1 = w.connect("ru1")
    for i in range(5):
        ru1.log.warn(f"a{i}")
    inbox.wait(5)
    smo.close()  # flush() waits until the ack is sent
    w.nodes.remove(smo)
    for i in range(5):
        ru1.log.warn(f"b{i}")  # while smo is down
    ru1.flush()
    inbox2 = Inbox()
    w.connect("smo", inbox2)
    got = inbox2.wait(5)
    time.sleep(0.2)
    assert [e.data["message"] for e in inbox2.events] == [f"b{i}" for i in range(5)]
    assert [e.data["message"] for e in got] == [f"b{i}" for i in range(5)]


def test_route_status(w: World):
    inbox = Inbox()
    w.connect("smo", inbox)
    ru1 = w.connect("ru1")
    ru1.log.error("x")
    inbox.wait(1)
    deadline = time.monotonic() + 5
    while w.hub.routes("lab")[0]["acked"] == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    (r,) = w.hub.routes("lab")
    assert (r["name"], r["to"], r["delivered"], r["queued"]) == ("ru-alarms-to-smo", "smo", 1, 0)
    assert r["acked"] > 0


def test_consumes_is_enforced_for_package_consumers():
    lab = copy.deepcopy(LAB)
    lab["nodes"][2] = {"name": "smo", "package": "smo@1.0.0"}

    class Resolver:
        def __init__(self, consumes):
            self.consumes = consumes

        def resolve(self, ref):
            return ResolvedPackage(
                ref, "img", ("run",), {}, (), frozenset(), consumes=self.consumes
            )

    with pytest.raises(reconcile.LabError, match=r"doesn't consume node\.stage"):
        reconcile.up(
            parse(json.dumps(lab)),
            FakeRuntime(),
            FakeNetd(),
            packages=Resolver(frozenset({"node.log"})),
        )
    with pytest.raises(reconcile.LabError, match="consumes: nothing"):
        reconcile.up(parse(json.dumps(lab)), FakeRuntime(), FakeNetd(), packages=Resolver(None))
    reconcile.up(
        parse(json.dumps(lab)),
        FakeRuntime(),
        FakeNetd(),
        packages=Resolver(frozenset({"node.log", "node.stage"})),
    )


def test_sse_route_over_a_real_socket_with_resume(tmp_path: Path):
    import http.client

    import uvicorn
    from ranlab_controller.api import LabService, create_app
    from ranlab_controller.api.service import MemoryStore

    w = World(tmp_path)
    service = LabService(MemoryStore(), FakeRuntime, FakeNetd().session, events=w.bus)
    service.create(w.lab)
    app = create_app(service, bus=w.bus, agents=w.hub)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    try:
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        port = srv.servers[0].sockets[0].getsockname()[1]
        ru1 = w.connect("ru1")

        def read_events(headers: dict, n: int) -> list[dict]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/api/v1/streams?lab=lab&route=ru-alarms-to-smo", headers=headers)
            resp = conn.getresponse()
            assert resp.status == 200
            assert resp.getheader("content-type").startswith("text/event-stream")
            out, block = [], {}
            while len(out) < n:
                line = resp.readline().decode().rstrip("\n")
                if line == "":
                    if "data" in block:
                        out.append(block)
                    block = {}
                elif not line.startswith(":"):
                    key, _, value = line.partition(": ")
                    block[key] = value
            conn.close()
            return out

        got: list = []
        reader = threading.Thread(target=lambda: got.extend(read_events({}, 2)))
        reader.start()
        time.sleep(0.5)  # the SSE client is subscribed
        ru1.log.info("filtered")
        ru1.log.warn("one")
        ru1.log.error("two")
        reader.join(10)
        assert [(e["event"], json.loads(e["data"])["data"]["message"]) for e in got] == [
            ("node.log", "one"),
            ("node.log", "two"),
        ]
        assert got[0]["id"] == str(json.loads(got[0]["data"])["seq"])
        # Resume: everything after "one", from the log.
        again = read_events({"Last-Event-ID": got[0]["id"]}, 1)
        assert json.loads(again[0]["data"])["data"]["message"] == "two"
    finally:
        srv.should_exit = True
        t.join(5)
        w.close()


def test_replay_and_live_overlap_delivers_each_event_once(w: World):
    """The race that dedupe-by-seq exists for. On the hub's loop: publish (the bus
    schedules hand-offs to the route's subscription, not yet run), then replay
    from the log in the same step. Each event is then reachable twice: from the
    replay now, and from the subscription when its hand-off runs."""
    inbox = Inbox()
    w.connect("smo", inbox)
    (route,) = w.hub.router.routes["lab"]

    async def race() -> None:
        for i in range(3):
            w.bus.publish("node.log", "lab", "ru1", {"level": "warn", "message": f"r{i}"})
        w.hub.router.consumer_connected(route)  # replays r0..r2 from the log right now

    w.hub._call(race())
    inbox.wait(3)
    time.sleep(0.3)  # the late hand-offs have run by now
    assert [e.data["message"] for e in inbox.events] == ["r0", "r1", "r2"]

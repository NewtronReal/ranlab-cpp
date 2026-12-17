"""The WebSocket event stream: replay, live, resume, gaps, overflow, disconnects."""

from __future__ import annotations

import json
import threading
import time

import pytest
from fakes import FakeNetd, FakeRuntime
from fastapi.testclient import TestClient
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.events import EventBus
from ranlab_controller.api.service import MemoryStore
from ranlab_controller.store import Database, EventLog
from starlette.websockets import WebSocketDisconnect


def make(queue_size: int = 1000):
    db = Database(":memory:")
    bus = EventBus(EventLog(db), queue_size=queue_size)
    service = LabService(MemoryStore(), FakeRuntime, FakeNetd().session, events=bus)
    return TestClient(create_app(service, bus=bus)), bus, db


def pub(bus: EventBus, n: int, lab: str = "x", topic: str = "t") -> None:
    for i in range(n):
        bus.publish(topic, lab, None, {"i": i})


def read_until_live(ws) -> tuple[list[int], int]:
    seqs = []
    while True:
        m = ws.receive_json()
        if m.get("type") == "live":
            return seqs, m["last_seq"]
        seqs.append(m["seq"])


def test_replay_then_live():
    client, bus, _ = make()
    pub(bus, 3)
    with client.websocket_connect("/api/v1/ws?after=0") as ws:
        assert read_until_live(ws) == ([1, 2, 3], 3)
        pub(bus, 1)
        e = ws.receive_json()
        assert e["seq"] == 4 and set(e) == {"seq", "ts", "topic", "lab", "node", "data"}


def test_resume_after_seq_and_filters():
    client, bus, _ = make()
    pub(bus, 2, lab="x")
    pub(bus, 2, lab="y")
    pub(bus, 2, lab="x", topic="node.status")
    with client.websocket_connect("/api/v1/ws?after=1&lab=x") as ws:
        assert read_until_live(ws)[0] == [2, 5, 6]
    with client.websocket_connect("/api/v1/ws?lab=x&topic=node.status&topic=other") as ws:
        assert read_until_live(ws)[0] == [5, 6]


def test_events_last_seq_is_a_safe_resume_point():
    """An event published while the query runs must not fall behind last_seq: a
    client that resumes the stream from last_seq would never see it."""
    client, bus, _ = make()
    pub(bus, 2)
    original = bus.log.after

    def after_then_publish(*a, **k):
        page = original(*a, **k)
        bus.publish("t", "x", None, {"late": True})  # after the query saw the table
        return page

    bus.log.after = after_then_publish  # type: ignore[method-assign]
    body = client.get("/api/v1/events", params={"topic": "t"}).json()
    bus.log.after = original  # type: ignore[method-assign]
    assert [e["seq"] for e in body["events"]] == [1, 2]
    assert body["last_seq"] == 2  # so resuming after 2 delivers the late event 3


def test_node_filter_applies_to_replay_and_live():
    client, bus, _ = make()
    for node in ("a", "b", None, "a"):
        bus.publish("node.log", "x", node, {})
    bus.publish("node.log", "y", "a", {})  # same node name, other lab
    with client.websocket_connect("/api/v1/ws?lab=x&node=a") as ws:
        assert read_until_live(ws)[0] == [1, 4]
        bus.publish("node.log", "x", "b", {})
        bus.publish("node.log", "x", "a", {})
        assert ws.receive_json()["seq"] == 7  # 6 (node b) was filtered out live too
    r = client.get("/api/v1/events", params={"lab": "x", "node": "a", "limit": 1, "newest": True})
    assert [e["seq"] for e in r.json()["events"]] == [7]
    assert client.get("/api/v1/events", params={"node": "Not A Name"}).status_code == 422


def test_gap_is_announced_when_history_was_trimmed():
    client, bus, db = make()
    pub(bus, 8)
    db.conn.execute("DELETE FROM events WHERE seq <= 5")  # as trimming would
    with client.websocket_connect("/api/v1/ws?after=2") as ws:
        assert ws.receive_json() == {"type": "gap", "after": 2, "oldest": 6}
        assert read_until_live(ws)[0] == [6, 7, 8]
    with client.websocket_connect("/api/v1/ws?after=5") as ws:  # nothing missing
        assert ws.receive_json()["seq"] == 6


def test_events_published_during_replay_arrive_exactly_once():
    client, bus, _ = make()
    pub(bus, 3)
    original = bus.log.after
    calls = {"n": 0}

    def after_with_race(*a, **kw):
        # Publish while the replay is reading: these events are in the log (so the
        # replay returns them) and in the subscription queue (subscribed first).
        if calls["n"] == 0:
            pub(bus, 2)
        calls["n"] += 1
        return original(*a, **kw)

    bus.log.after = after_with_race  # type: ignore[method-assign]
    with client.websocket_connect("/api/v1/ws") as ws:
        seqs, last = read_until_live(ws)
        assert seqs == [1, 2, 3, 4, 5] and last == 5
        pub(bus, 1)
        assert ws.receive_json()["seq"] == 6  # 4 and 5 were not sent twice


def test_slow_client_is_closed_with_try_again_later():
    client, bus, _ = make(queue_size=2)
    with client.websocket_connect("/api/v1/ws") as ws:
        assert read_until_live(ws) == ([], 0)
        # Publish 10 events from inside the server's event loop, in one callback:
        # all 10 hand-offs are queued before the stream task can run again, so its
        # queue of 2 overflows. (Publishing from this thread lets the server keep
        # up, one event at a time, and nothing overflows.)
        sub = bus._subs[0]
        sub.loop.call_soon_threadsafe(pub, bus, 10)
        with pytest.raises(WebSocketDisconnect) as e:
            for _ in range(20):  # bounded: a wrong expectation fails instead of hanging
                ws.receive_json()
        assert e.value.code == 1013
        assert "reconnect with after=0" in e.value.reason


def test_disconnect_releases_the_subscription():
    client, bus, _ = make()
    with client.websocket_connect("/api/v1/ws") as ws:
        read_until_live(ws)
        assert bus.subscribers == 1
    for _ in range(100):  # the server notices without any event being published
        if bus.subscribers == 0:
            break
        time.sleep(0.02)
    assert bus.subscribers == 0


def test_bad_parameters_are_rejected():
    client, _, _ = make()
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/v1/ws?after=-1") as ws:
        ws.receive_json()


def test_reconnect_resumes_over_a_real_socket():
    """The acceptance check: a real client disconnects, misses events, resumes."""
    import uvicorn
    from websockets.sync.client import connect

    client, bus, _ = make()
    srv = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=0, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    url = f"ws://127.0.0.1:{srv.servers[0].sockets[0].getsockname()[1]}/api/v1/ws"
    try:
        pub(bus, 2)
        seen: list[int] = []
        with connect(url) as ws:
            while (m := json.loads(ws.recv(timeout=5))).get("type") != "live":
                seen.append(m["seq"])
        pub(bus, 3)  # published while disconnected
        with connect(f"{url}?after={seen[-1]}") as ws:
            while (m := json.loads(ws.recv(timeout=5))).get("type") != "live":
                seen.append(m["seq"])
            pub(bus, 1)
            seen.append(json.loads(ws.recv(timeout=5))["seq"])
        assert seen == [1, 2, 3, 4, 5, 6]
    finally:
        srv.should_exit = True
        t.join(5)

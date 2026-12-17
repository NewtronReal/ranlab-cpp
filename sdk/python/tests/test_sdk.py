"""The Python SDK against the real agent hub (ranlab_controller.agenthub)."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import ranlab

agenthub = pytest.importorskip("ranlab_controller.agenthub")


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.lock = threading.Lock()

    def publish(self, topic, lab, node, data) -> None:
        with self.lock:
            self.events.append((topic, data))

    def topics(self, *wanted: str) -> list[tuple[str, dict[str, Any]]]:
        with self.lock:
            return [e for e in self.events if e[0] in wanted]

    def wait_for(self, pred, timeout: float = 10) -> list:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                snapshot = list(self.events)
            if pred(snapshot):
                return snapshot
            time.sleep(0.01)
        raise AssertionError(f"condition not met; events: {snapshot}")


@pytest.fixture
def hub(tmp_path: Path):
    rec = Recorder()
    h = agenthub.AgentHub(rec, tmp_path / "a")
    h.start()
    h.recorder = rec
    yield h
    h.stop()


def node_for(hub, level: str = "info", **kw) -> ranlab.Node:
    hub.open_node("lab", "ru1", level)
    n = ranlab.connect(str(hub.socket_path("lab", "ru1")), **kw)
    assert n.wait_connected(5)
    return n


def test_no_socket_means_no_op(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("RANLAB_AGENT_SOCKET", str(tmp_path / "missing.sock"))
    n = ranlab.connect()
    assert not n.enabled and not n.connected
    t = time.perf_counter()
    for i in range(10_000):
        n.stage("boot")
        n.metric("x", i)
        n.log.error("nobody listens")
    with n.stage_span("s"):
        pass
    assert time.perf_counter() - t < 1.0
    assert n.flush() and n.dropped == 0
    n.close()


def test_reports_arrive_in_order_as_events(hub):
    with node_for(hub, "debug") as n:
        assert (n.lab, n.name, n.log_level) == ("lab", "ru1", "debug")
        n.stage("boot", "ok")
        n.metric("ptp_offset_ns", 42.5, labels={"port": "fh0"})
        n.log.debug("hello", slot=1)
        n.event("carrier", {"cc": 0})
        assert n.flush()
    rec = hub.recorder
    got = rec.wait_for(lambda ev: len([e for e in ev if e[0] != "node.agent"]) >= 4)
    reports = [e for e in got if e[0] != "node.agent"]
    assert reports == [
        ("node.stage", {"name": "boot", "status": "ok", "detail": {}}),
        ("node.metric", {"name": "ptp_offset_ns", "value": 42.5, "labels": {"port": "fh0"}}),
        ("node.log", {"level": "debug", "message": "hello", "fields": {"slot": 1}}),
        ("node.event", {"name": "carrier", "data": {"cc": 0}}),
    ]
    hello = rec.topics("node.agent")[0][1]
    assert hello["sdk"] == "python" and hello["version"] == ranlab.__version__


def test_log_level_comes_from_the_controller(hub):
    with node_for(hub, "warn") as n:
        n.log.info("filtered out in the node, never sent")
        n.log.warn("kept")
        n.log.error("kept too")
        n.flush()
    logs = hub.recorder.wait_for(lambda ev: len([e for e in ev if e[0] == "node.log"]) >= 2)
    assert [e[1]["message"] for e in logs if e[0] == "node.log"] == ["kept", "kept too"]
    with pytest.raises(ValueError):
        n.log("loud", "x")


def test_stage_span(hub):
    with node_for(hub) as n:
        with n.stage_span("netconf-up"):
            pass
        with pytest.raises(RuntimeError, match="no ssh"), n.stage_span("ptp-locked"):
            raise RuntimeError("no ssh")
        n.flush()
    got = hub.recorder.wait_for(lambda ev: len([e for e in ev if e[0] == "node.stage"]) >= 4)
    stages = [(d["name"], d["status"], d["detail"]) for t, d in got if t == "node.stage"]
    assert stages == [
        ("netconf-up", "running", {}),
        ("netconf-up", "ok", {}),
        ("ptp-locked", "running", {}),
        ("ptp-locked", "failed", {"error": "RuntimeError: no ssh"}),
    ]
    with pytest.raises(ValueError):
        n.stage("x", "done")


def test_calls_never_block_when_the_hub_does_not_answer(tmp_path: Path):
    # A socket that accepts connections but never replies: the sender thread is
    # stuck waiting for hello_reply; the caller must not notice.
    path = tmp_path / "mute.sock"
    mute = socket.socket(socket.AF_UNIX)
    mute.bind(str(path))
    mute.listen(1)
    try:
        n = ranlab.connect(str(path), queue_size=10)
        t = time.perf_counter()
        for i in range(10_000):
            n.metric("x", i)
        assert time.perf_counter() - t < 1.0
        assert n.dropped == 10_000 - 10  # drop-oldest: only the newest 10 remain
        assert not n.flush(timeout=0.2)
    finally:
        mute.close()


def test_drops_are_reported_after_reconnecting(hub):
    n = node_for(hub, queue_size=10, heartbeat=0.1)
    hub.close_lab("lab")  # the hub goes away; the SDK starts reconnecting
    hub.recorder.wait_for(lambda ev: any(d.get("state") == "disconnected" for _, d in ev))
    for i in range(50):
        n.metric("m", i)
    assert n.dropped == 40
    hub.open_node("lab", "ru1")  # back: same path, new socket
    got = hub.recorder.wait_for(
        lambda ev: (
            any(d.get("state") == "drops" for _, d in ev)
            and len([e for e in ev if e[0] == "node.metric"]) >= 10
        )
    )
    values = [d["value"] for t, d in got if t == "node.metric"]
    assert values == list(range(40, 50))  # the newest survived, in order
    assert [d["drops"] for t, d in got if d.get("state") == "drops"] == [40]
    n.close()


def test_reconnects_after_a_hub_restart(hub, tmp_path: Path):
    n = node_for(hub)
    n.stage("before")
    n.flush()
    hub.stop()  # the API restarts...
    rec2 = Recorder()
    hub2 = agenthub.AgentHub(rec2, hub.directory)
    hub2.start()
    try:
        hub2.open_node("lab", "ru1")
        n.stage("after")
        rec2.wait_for(
            lambda ev: ("node.stage", {"name": "after", "status": "ok", "detail": {}}) in ev
        )
    finally:
        n.close()
        hub2.stop()


def test_many_threads_lose_nothing_and_keep_per_thread_order(hub):
    with node_for(hub, queue_size=100_000) as n:

        def work(t: int) -> None:
            for i in range(500):
                n.metric(f"t{t}", i)

        threads = [threading.Thread(target=work, args=(t,)) for t in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert n.flush(10)
    got = hub.recorder.wait_for(lambda ev: len([e for e in ev if e[0] == "node.metric"]) >= 4000)
    for t in range(8):
        assert [d["value"] for k, d in got if k == "node.metric" and d["name"] == f"t{t}"] == list(
            range(500)
        )


def test_close_flushes_and_stops_the_thread(hub):
    n = node_for(hub)
    for i in range(100):
        n.metric("m", i)
    n.close()
    assert not n._sender.is_alive()
    hub.recorder.wait_for(lambda ev: len([e for e in ev if e[0] == "node.metric"]) == 100)
    n.stage("after close")  # ignored, no error

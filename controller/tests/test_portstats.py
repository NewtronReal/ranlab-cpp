from __future__ import annotations

from typing import Any

import pytest
from ranlab_controller.portstats import PortStatsPoller


class Source:
    """A netd stand-in: returns whatever `ports` holds; a context manager like NetdClient."""

    def __init__(self) -> None:
        self.ports: list[dict[str, Any]] = []
        self.fail = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def capture_stats(self, lab=None):
        if self.fail:
            raise ConnectionError("netd is down")
        return [dict(p) for p in self.ports]


class Bus:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str, dict]] = []

    def publish(self, topic, lab, node, data):
        self.events.append((topic, lab, node, data))


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def port(packets: int, nbytes: int, drops: int = 0, running: bool = True, node: str = "ru1"):
    return {
        "lab": "x",
        "node": node,
        "iface": "fh0",
        "name": "rl1",
        "packets": packets,
        "bytes": nbytes,
        "drops": drops,
        "running": running,
        "error": "",
        "from_node": {},
        "to_node": {},
        "vlans": {},
        "ethertypes": {},
    }


@pytest.fixture
def env():
    src, bus, clock = Source(), Bus(), Clock()
    return src, bus, clock, PortStatsPoller(lambda: src, bus, clock=clock)


def test_rates_from_cumulative_counters(env):
    src, bus, clock, poller = env
    src.ports = [port(100, 10_000)]
    first = poller.poll_once()
    assert first[0]["pps"] == 0  # no rate without a previous sample
    clock.t += 2
    src.ports = [port(300, 30_000, drops=4)]
    (d,) = poller.poll_once()
    assert (d["pps"], d["bps"], d["drops_per_s"]) == (100.0, 80_000.0, 2.0)  # bits per second
    topic, lab, node, data = bus.events[-1]
    assert (topic, lab, node, data["iface"]) == ("port.stats", "x", "ru1", "fh0")
    assert "lab" not in data and "node" not in data  # they are the event's own fields


def test_idle_ports_are_not_republished_but_the_drop_to_zero_is(env):
    src, bus, clock, poller = env
    src.ports = [port(10, 1000)]
    poller.poll_once()
    clock.t += 1
    src.ports = [port(20, 2000)]
    poller.poll_once()  # active: 10 pps
    clock.t += 1
    poller.poll_once()  # stopped: 0 pps goes out once
    for _ in range(5):
        clock.t += 1
        poller.poll_once()  # quiet
    assert [e[3]["pps"] for e in bus.events] == [0.0, 10.0, 0.0]
    assert poller.latest("x")[0]["pps"] == 0.0  # the REST view is always current


def test_a_restarted_worker_gives_no_negative_rate(env):
    src, _, clock, poller = env
    src.ports = [port(1000, 100_000)]
    poller.poll_once()
    clock.t += 1
    src.ports = [port(5, 500)]  # the counters went back: a new worker
    (d,) = poller.poll_once()
    assert d["pps"] == 0.0
    clock.t += 1
    src.ports = [port(15, 1500)]
    (d,) = poller.poll_once()
    assert d["pps"] == 10.0


def test_a_stopped_capture_is_published_and_vanished_ports_are_forgotten(env):
    src, bus, clock, poller = env
    src.ports = [port(1, 60), port(1, 60, node="du1")]
    poller.poll_once()
    clock.t += 1
    src.ports = [port(1, 60, running=False), port(1, 60, node="du1")]
    poller.poll_once()
    assert bus.events[-1][3]["running"] is False and bus.events[-1][2] == "ru1"
    assert [p["node"] for p in poller.latest("x")] == ["du1", "ru1"]
    src.ports = []
    poller.poll_once()
    assert poller.latest("x") == []
    assert poller.latest("other") == []


def test_the_thread_survives_netd_failures(env):
    import time

    src, bus, _, _ = env
    poller = PortStatsPoller(lambda: src, bus, interval=0.02)
    src.fail = True
    poller.start()
    try:
        time.sleep(0.1)
        src.fail = False
        src.ports = [port(1, 60)]
        deadline = time.monotonic() + 2
        while not bus.events and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        poller.stop()
    assert bus.events, "polling resumed after netd came back"

"""One conformance suite for every SDK (README: "Both SDKs pass one conformance
suite"). Each SDK has a small driver program that performs named scenarios; this
test runs the driver against the real agent hub and checks what the hub saw.
A behaviour difference between the SDKs fails here."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

agenthub = pytest.importorskip("ranlab_controller.agenthub")

ROOT = Path(__file__).resolve().parents[2]
CPP_DRIVER = Path(
    os.environ.get("RANLAB_SDK_CPP_DRIVER", ROOT / "build/sdk-cpp/conformance_driver")
)
DRIVERS = {
    "python": [sys.executable, str(Path(__file__).with_name("driver_python.py"))],
    "cpp": [str(CPP_DRIVER)],
}


@pytest.fixture(params=sorted(DRIVERS))
def sdk(request) -> str:
    if request.param == "cpp" and not CPP_DRIVER.exists():
        pytest.skip(f"C++ driver not built ({CPP_DRIVER}); run make sdk-cpp")
    return request.param


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.lock = threading.Lock()

    def publish(self, topic, lab, node, data) -> None:
        with self.lock:
            self.events.append((topic, data))

    def of(self, *topics: str) -> list[tuple[str, dict[str, Any]]]:
        with self.lock:
            return [e for e in self.events if e[0] in topics]

    def wait_for(self, pred, timeout: float = 10) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if pred(list(self.events)):
                    return
            time.sleep(0.01)
        raise AssertionError(f"condition not met; events: {self.events}")


@pytest.fixture
def hub(tmp_path: Path):
    rec = Recorder()
    h = agenthub.AgentHub(rec, tmp_path / "a")
    h.start()
    h.rec = rec
    yield h
    h.stop()


def start(sdk: str, scenario: str, path: Path | str, **env: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [*DRIVERS[sdk], scenario, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **env},
    )


def run(sdk: str, scenario: str, path: Path | str, **env: str) -> str:
    p = start(sdk, scenario, path, **env)
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, f"{sdk} {scenario} failed: {out}\n{err}"
    return out


def socket_for(hub, level: str = "info") -> Path:
    hub.open_node("lab", "n1", level)
    return hub.socket_path("lab", "n1")


def reports(hub) -> list[tuple[str, dict[str, Any]]]:
    return [e for e in hub.rec.events if e[0] != "node.agent"]


def test_reports_arrive_in_order(sdk: str, hub):
    out = run(sdk, "reports", socket_for(hub))
    assert out.strip().endswith("done")
    hub.rec.wait_for(lambda ev: len([e for e in ev if e[0] != "node.agent"]) >= 4)
    assert reports(hub) == [
        ("node.stage", {"name": "boot", "status": "ok", "detail": {}}),
        ("node.metric", {"name": "ptp_offset_ns", "value": 42.5, "labels": {"port": "fh0"}}),
        ("node.log", {"level": "warn", "message": "PRACH late", "fields": {"slot": 3}}),
        ("node.event", {"name": "carrier", "data": {"cc": 0}}),
    ]
    hello = hub.rec.of("node.agent")[0][1]
    assert hello["state"] == "connected" and hello["sdk"] == sdk and hello["version"] == "0.1.0"
    assert hello["pid"] > 0


def test_log_level_from_the_controller(sdk: str, hub):
    run(sdk, "loglevel", socket_for(hub, "warn"))
    hub.rec.wait_for(lambda ev: len([e for e in ev if e[0] == "node.log"]) >= 2)
    time.sleep(0.1)
    assert [d["message"] for _, d in hub.rec.of("node.log")] == ["kept", "kept too"]


def test_stage_span(sdk: str, hub):
    run(sdk, "span", socket_for(hub))
    hub.rec.wait_for(lambda ev: len([e for e in ev if e[0] == "node.stage"]) >= 4)
    stages = [(d["name"], d["status"]) for _, d in hub.rec.of("node.stage")]
    assert stages == [
        ("netconf-up", "running"),
        ("netconf-up", "ok"),
        ("ptp-locked", "running"),
        ("ptp-locked", "failed"),
    ]
    assert hub.rec.of("node.stage")[3][1]["detail"]["error"]  # says why


def test_no_socket_is_a_fast_no_op(sdk: str, tmp_path: Path):
    out = run(sdk, "noop", tmp_path / "missing.sock")
    words = out.split()
    assert words[:2] == ["enabled", "0"] and int(words[3]) < 2000, out


def test_calls_never_block_and_drop_oldest(sdk: str, tmp_path: Path):
    path = tmp_path / "mute.sock"
    mute = socket.socket(socket.AF_UNIX)
    mute.bind(str(path))
    mute.listen(4)  # accepts connections, never answers
    try:
        out = run(sdk, "mute", path).split()
    finally:
        mute.close()
    stats = dict(zip(out[::2], out[1::2], strict=True))
    assert int(stats["elapsed_ms"]) < 2000, stats
    # A queue of 10 (the C++ queue rounds up to 16): everything else was dropped.
    assert 10_000 - 16 <= int(stats["dropped"]) <= 10_000 - 10, stats
    assert stats["flushed"] == "0"


def test_drops_are_reported_after_reconnecting(sdk: str, hub):
    path = socket_for(hub)
    p = start(sdk, "drops", path, RANLAB_SDK_HEARTBEAT_MS="100")
    try:
        assert p.stdout.readline().strip() == "connected"
        hub.close_lab("lab")
        hub.rec.wait_for(lambda ev: any(d.get("state") == "disconnected" for _, d in ev))
        p.stdin.write("go\n")
        p.stdin.flush()
        sent = p.stdout.readline().split()
        assert sent[0] == "sent" and int(sent[1]) >= 34  # 50 into a queue of 10 (or 16)
        hub.open_node("lab", "n1")
        p.stdin.write("go\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "done"
    finally:
        p.communicate(timeout=30)
    hub.rec.wait_for(lambda ev: any(d.get("state") == "drops" for _, d in ev))
    values = [d["value"] for t, d in hub.rec.events if t == "node.metric"]
    drops = sum(d["drops"] for _, d in hub.rec.events if d.get("state") == "drops")
    assert values == list(range(50 - len(values), 50))  # the newest survived, in order
    assert drops + len(values) == 50


def test_inspectors_and_actions(sdk: str, hub):
    path = socket_for(hub)
    p = start(sdk, "invoke", path)
    try:
        assert p.stdout.readline().strip() == "ready"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            s = hub.session("lab", "n1")
            if s is not None and len(s.inspectors) == 2 and len(s.actions) == 1:
                break
            time.sleep(0.02)
        assert hub.invoke("lab", "n1", "inspector", "state") == {"n": 7}
        assert hub.invoke("lab", "n1", "action", "add", {"x": 41}) == {"sum": 42}
        with pytest.raises(agenthub.InvokeFailed, match="boom"):
            hub.invoke("lab", "n1", "inspector", "broken")
        add = next(a for a in hub.session("lab", "n1").actions if a["name"] == "add")
        assert add["inputSchema"]["required"] == ["x"]
    finally:
        p.stdin.close()
        p.communicate(timeout=30)


def test_watched_values_are_rate_limited_and_latest_wins(hub):
    if not CPP_DRIVER.exists():
        pytest.skip("C++ driver not built")
    run("cpp", "watched", socket_for(hub))  # Watched<T> is C++ only
    hub.rec.wait_for(lambda ev: any(d.get("value") == 7 for t, d in ev if t == "node.metric"))
    values = [
        d["value"] for t, d in hub.rec.events if t == "node.metric" and d["name"] == "ru_state"
    ]
    assert values[-1] == 7 and 100 in values
    assert len(values) <= 5, values  # 100 assignments in a burst, a handful of reports

"""The agent hub over real Unix sockets, with a minimal blocking client."""

from __future__ import annotations

import json
import os
import socket
import stat
import struct
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from ranlab_controller.agenthub import AgentHub, AgentHubError
from ranlab_controller.agenthub import hub as hubmod

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = Draft202012Validator(json.loads((ROOT / "proto/agent.schema.json").read_text()))
HELLO = {"type": "hello", "protocol": 1, "sdk": "test", "version": "0.0.1", "pid": 4242}


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, str | None, str | None, dict[str, Any]]] = []
        self.lock = threading.Lock()

    def publish(self, topic, lab, node, data) -> None:
        with self.lock:
            self.events.append((topic, lab, node, data))

    def wait(self, n: int, timeout: float = 5) -> list:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.events) >= n:
                    return list(self.events)
            time.sleep(0.01)
        raise AssertionError(f"expected {n} events, got {self.events}")


class Node:
    """What an SDK does, by hand: frames over a Unix socket."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(str(path))

    def send(self, msg: dict[str, Any]) -> None:
        SCHEMA.validate(msg) if msg.get("type") in {
            "hello",
            "stage",
            "metric",
            "log",
            "event",
        } else None
        data = json.dumps(msg).encode()
        self.sock.sendall(struct.pack(">I", len(data)) + data)

    def recv(self) -> dict[str, Any] | None:
        head = self._exact(4)
        if head is None:
            return None
        (n,) = struct.unpack(">I", head)
        msg = json.loads(self._exact(n) or b"")
        SCHEMA.validate(msg)  # everything the hub sends follows the contract
        return msg

    def _exact(self, n: int) -> bytes | None:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def setup(tmp_path: Path):
    rec = Recorder()
    hub = AgentHub(rec, tmp_path / "agents", heartbeat=0.2)
    hub.start()
    yield hub, rec
    hub.stop()


def connect(hub: AgentHub, lab="lab1", node="ru1") -> Node:
    hub.open_node(lab, node, log_level="debug")
    return Node(hub.socket_path(lab, node))


def test_hello_reply_and_reports_become_events(setup):
    hub, rec = setup
    n = connect(hub)
    n.send(HELLO)
    reply = n.recv()
    assert reply == {
        "type": "hello_reply",
        "protocol": 1,
        "lab": "lab1",
        "node": "ru1",
        "logLevel": "debug",
        "routes": [],
    }
    n.send({"type": "stage", "name": "boot", "status": "ok"})
    n.send({"type": "metric", "name": "ptp_offset_ns", "value": 42, "labels": {"port": "fh0"}})
    n.send({"type": "log", "level": "warn", "message": "PRACH late", "fields": {"slot": 3}})
    n.send({"type": "event", "name": "carrier", "data": {"cc": 0}})
    events = rec.wait(5)
    assert events[0] == (
        "node.agent",
        "lab1",
        "ru1",
        {"state": "connected", "sdk": "test", "version": "0.0.1", "pid": 4242},
    )
    assert events[1:] == [
        ("node.stage", "lab1", "ru1", {"name": "boot", "status": "ok", "detail": {}}),
        (
            "node.metric",
            "lab1",
            "ru1",
            {"name": "ptp_offset_ns", "value": 42, "labels": {"port": "fh0"}},
        ),
        (
            "node.log",
            "lab1",
            "ru1",
            {"level": "warn", "message": "PRACH late", "fields": {"slot": 3}},
        ),
        ("node.event", "lab1", "ru1", {"name": "carrier", "data": {"cc": 0}}),
    ]
    s = hub.session("lab1", "ru1")
    assert s is not None and (s.sdk, s.pid) == ("test", 4242)
    n.close()
    assert rec.wait(6)[5] == (
        "node.agent",
        "lab1",
        "ru1",
        {"state": "disconnected", "reason": "closed by the node"},
    )
    assert hub.session("lab1", "ru1") is None


def test_identity_comes_from_the_socket(setup):
    hub, rec = setup
    hub.open_node("lab1", "du1")
    n = connect(hub, node="ru1")
    n.send({**HELLO, "node": "du1", "lab": "other"})  # claims are ignored
    n.recv()
    n.send({"type": "stage", "name": "boot", "status": "ok", "node": "du1"})
    assert {(e[1], e[2]) for e in rec.wait(2)} == {("lab1", "ru1")}


def test_first_message_must_be_hello(setup):
    hub, rec = setup
    n = connect(hub)
    n.send({"type": "stage", "name": "boot", "status": "ok"})
    assert n.recv() == {
        "type": "error",
        "code": "HELLO_REQUIRED",
        "message": "the first message must be hello",
    }
    assert n.recv() is None  # closed
    time.sleep(0.1)
    assert rec.events == []


def test_unsupported_protocol(setup):
    hub, _ = setup
    n = connect(hub)
    n.send({**HELLO, "protocol": 2})
    err = n.recv()
    assert err["code"] == "PROTOCOL" and "speaks 1" in err["message"]
    assert n.recv() is None


def test_hello_timeout(setup, monkeypatch):
    monkeypatch.setattr(hubmod, "HELLO_TIMEOUT", 0.2)
    hub, _ = setup
    n = connect(hub)
    assert n.recv()["code"] == "HELLO_REQUIRED"
    assert n.recv() is None


def test_bad_message_keeps_the_session(setup):
    hub, rec = setup
    n = connect(hub)
    n.send(HELLO)
    n.recv()
    for bad, why in [
        ({"type": "stage", "name": "boot", "status": "done"}, "status"),
        ({"type": "metric", "name": "x", "value": "42"}, "number"),
        ({"type": "metric", "name": "x", "value": True}, "number"),
        ({"type": "log", "level": "loud", "message": "x"}, "level"),
        ({"type": "teleport"}, "unknown message type"),
        ({"type": "stage", "name": "has space", "status": "ok"}, "name"),
    ]:
        data = json.dumps(bad).encode()
        n.sock.sendall(struct.pack(">I", len(data)) + data)
        err = n.recv()
        assert err["code"] == "BAD_MESSAGE" and why in err["message"], (bad, err)
    n.send({"type": "stage", "name": "boot", "status": "ok"})
    assert rec.wait(2)[1][0] == "node.stage"


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        (struct.pack(">I", (1 << 20) + 1), "exceeds"),
        (struct.pack(">I", 3) + b"{x}", "not JSON"),
        (struct.pack(">I", 2) + b"[]", "not a JSON object"),
    ],
)
def test_broken_frames_end_the_session(setup, raw: bytes, why: str):
    hub, rec = setup
    n = connect(hub)
    n.send(HELLO)
    n.recv()
    n.sock.sendall(raw)
    err = n.recv()
    assert err["code"] == "BAD_FRAME" and why in err["message"]
    assert n.recv() is None
    topic, _, _, data = rec.wait(2)[1]
    assert topic == "node.agent" and data["state"] == "disconnected"
    assert data["reason"].startswith("protocol error")


def test_reconnect_replaces_the_old_session(setup):
    hub, rec = setup
    old = connect(hub)
    old.send(HELLO)
    old.recv()
    new = Node(hub.socket_path("lab1", "ru1"))
    new.send({**HELLO, "pid": 7})
    assert new.recv()["type"] == "hello_reply"
    # The old connection is closed (a heartbeat may arrive first).
    while (m := old.recv()) is not None:
        assert m["type"] == "heartbeat"
    states = [(e[3]["state"], e[3].get("pid"), e[3].get("reason")) for e in rec.wait(3)]
    assert states == [
        ("connected", 4242, None),
        ("disconnected", None, "replaced by a new connection"),
        ("connected", 7, None),
    ]
    assert hub.session("lab1", "ru1").pid == 7
    time.sleep(0.1)
    assert len(rec.events) == 3  # the old connection ending later doesn't publish again


def test_heartbeats_both_ways(setup):
    hub, rec = setup
    n = connect(hub)
    n.send(HELLO)
    n.recv()
    assert n.recv() == {"type": "heartbeat"}  # interval 0.2 s in these tests
    n.send({"type": "heartbeat", "drops": 0})
    n.send({"type": "heartbeat", "drops": 5})
    assert rec.wait(2)[1] == ("node.agent", "lab1", "ru1", {"state": "drops", "drops": 5})
    assert hub.session("lab1", "ru1").drops == 5


def test_register_is_kept_on_the_session(setup):
    hub, rec = setup
    n = connect(hub)
    n.send(HELLO)
    n.recv()
    inspectors = [{"name": "prb_map", "ui": "table", "outputSchema": {"type": "array"}}]
    n.send({"type": "register", "inspectors": inspectors, "actions": [{"name": "reset"}]})
    assert rec.wait(2)[1][0] == "node.registry"
    s = hub.session("lab1", "ru1")
    assert s.inspectors == inspectors and s.actions == [{"name": "reset"}]


def test_directories_permissions_and_close(setup):
    hub, rec = setup
    n = connect(hub)
    n.send(HELLO)
    n.recv()
    sock = hub.socket_path("lab1", "ru1")
    mode = lambda p: stat.S_IMODE(p.stat().st_mode)  # noqa: E731
    assert mode(hub.directory) == 0o700 and mode(hub.directory / "lab1") == 0o700
    assert mode(sock.parent) == 0o755 and mode(sock) == 0o666
    assert stat.S_ISSOCK(sock.lstat().st_mode)
    assert hub.open_node("lab1", "ru1") == sock.parent  # idempotent
    hub.close_lab("lab1")
    assert n.recv() is None
    assert rec.wait(2)[1][3] == {"state": "disconnected", "reason": "lab closed"}
    assert not (hub.directory / "lab1").exists()
    assert hub.nodes() == []


def test_stale_socket_is_replaced_but_other_files_are_not(setup, tmp_path):
    hub, _ = setup
    path = hub.socket_path("lab2", "ru1")
    path.parent.mkdir(parents=True)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(path))  # left behind by a crashed hub
    stale.close()
    hub.open_node("lab2", "ru1")
    n = Node(path)
    n.send(HELLO)
    assert n.recv()["type"] == "hello_reply"
    other = hub.socket_path("lab3", "ru1")
    other.parent.mkdir(parents=True)
    other.write_text("not a socket")
    with pytest.raises(AgentHubError, match="is not a socket"):
        hub.open_node("lab3", "ru1")
    assert other.read_text() == "not a socket"


def test_socket_path_length_limit(tmp_path):
    deep = tmp_path / ("d" * 60)
    hub = AgentHub(Recorder(), deep)
    with hub, pytest.raises(AgentHubError, match="Unix sockets allow 107"):
        hub.open_node("a" * 32, "b" * 32)


def test_default_dir(monkeypatch):
    monkeypatch.delenv("RANLAB_AGENT_DIR", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert str(hubmod.default_agent_dir()) == "/run/user/1000/ranlab/agents"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert str(hubmod.default_agent_dir()) == f"/tmp/ranlab-{os.getuid()}/agents"

"""NetdClient against a fake netd that speaks the framing (and misbehaves on demand)."""

from __future__ import annotations

import json
import socket
import struct
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from ranlab_controller.netd import NetdClient, NetdError, NetdUnavailable

Reply = Callable[[dict], dict]


class FakeNetd:
    """Serves one connection; `reply(request) -> response`; `drip` sends byte by byte."""

    def __init__(self, path: Path, reply: Reply, drip: bool = False) -> None:
        self.requests: list[dict] = []
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(path))
        self._srv.listen(1)
        self._reply, self._drip = reply, drip
        self._t = threading.Thread(target=self._serve, daemon=True)
        self._t.start()

    def _serve(self) -> None:
        conn, _ = self._srv.accept()
        with conn:
            while True:
                head = conn.recv(4, socket.MSG_WAITALL)
                if len(head) < 4:
                    return
                (n,) = struct.unpack(">I", head)
                req = json.loads(conn.recv(n, socket.MSG_WAITALL))
                self.requests.append(req)
                body = json.dumps(self._reply(req)).encode()
                frame = struct.pack(">I", len(body)) + body
                if self._drip:
                    for i in range(len(frame)):
                        conn.send(frame[i : i + 1])
                else:
                    conn.sendall(frame)

    def close(self) -> None:
        self._srv.close()


@pytest.fixture
def sock_path(tmp_path: Path) -> Path:
    return tmp_path / "netd.sock"


def ok(result: dict) -> Reply:
    return lambda req: {"id": req["id"], "ok": True, "result": result}


def test_call_sends_framed_request_and_returns_result(sock_path):
    fake = FakeNetd(sock_path, ok({"name": "rlbr-1", "changed": True}))
    with NetdClient(str(sock_path)) as c:
        assert c.ensure_switch("lab", "sw0") == {"name": "rlbr-1", "changed": True}
        assert c.ensure_switch("lab", "sw0")["name"] == "rlbr-1"
    assert fake.requests[0] == {
        "id": 1,
        "op": "ensure_switch",
        "args": {"lab": "lab", "switch": "sw0"},
    }
    assert fake.requests[1]["id"] == 2  # ids increase
    fake.close()


def test_reply_arriving_one_byte_at_a_time(sock_path):
    fake = FakeNetd(sock_path, ok({"links": [{"name": "rl" + "x" * 500}]}), drip=True)
    with NetdClient(str(sock_path)) as c:
        assert c.list()[0]["name"].startswith("rlxxx")
    fake.close()


def test_error_reply_raises_netd_error(sock_path):
    def reply(req):
        err = {"code": "EPERM", "errno": 1, "message": "refusing eth0"}
        return {"id": req["id"], "ok": False, "error": err}

    fake = FakeNetd(sock_path, reply)
    with NetdClient(str(sock_path)) as c, pytest.raises(NetdError) as e:
        c.teardown("lab")
    assert (e.value.code, e.value.errno, e.value.op) == ("EPERM", 1, "teardown")
    assert "refusing eth0" in str(e.value)
    fake.close()


def test_refused_uid_is_unavailable_not_error(sock_path):
    def reply(req):
        err = {"code": "EACCES", "errno": 13, "message": "uid 1000 may not use ranlab-netd"}
        return {"id": None, "ok": False, "error": err}

    fake = FakeNetd(sock_path, reply)
    with NetdClient(str(sock_path)) as c, pytest.raises(NetdUnavailable, match="may not use"):
        c.hello()
    fake.close()


def test_mismatched_id_is_detected(sock_path):
    fake = FakeNetd(sock_path, lambda req: {"id": req["id"] + 100, "ok": True, "result": {}})
    with NetdClient(str(sock_path)) as c, pytest.raises(NetdUnavailable, match="does not match"):
        c.hello()
    fake.close()


def test_protocol_version_is_checked(sock_path):
    fake = FakeNetd(sock_path, ok({"protocol": 2, "version": "x", "capabilities": {}}))
    with NetdClient(str(sock_path)) as c, pytest.raises(NetdUnavailable, match="protocol 2"):
        c.hello()
    fake.close()


def test_missing_socket_explains(sock_path):
    with pytest.raises(NetdUnavailable, match="is ranlab-netd running"):
        NetdClient(str(sock_path)).connect()


def test_socket_path_from_environment(monkeypatch):
    monkeypatch.setenv("RANLAB_NETD_SOCKET", "/tmp/elsewhere.sock")
    assert NetdClient().path == "/tmp/elsewhere.sock"
    assert NetdClient("/x.sock").path == "/x.sock"

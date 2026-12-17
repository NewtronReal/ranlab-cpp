"""`ranlab up/down --api URL` against a real uvicorn server (fakes behind it)."""

from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fakes import FakeNetd, FakeRuntime
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.service import MemoryStore
from ranlab_controller.cli import run

ROOT = Path(__file__).resolve().parents[2]
LAB = str(ROOT / "examples/labs/two-node-vlan.json")


@pytest.fixture
def server():
    rt, nd = FakeRuntime(), FakeNetd()
    app = create_app(LabService(MemoryStore(), lambda: rt, nd.session))
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]  # port 0: the OS picked a free one
    yield f"http://127.0.0.1:{port}", rt, nd
    srv.should_exit = True
    t.join(5)


def cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(list(argv), out, err)
    return code, out.getvalue(), err.getvalue()


def test_up_twice_and_down_through_the_api(server):
    url, _, nd = server
    code, out, err = cli("up", LAB, "--api", url)
    assert code == 0, err
    assert "4 fabric changes" in out and "pid 1001" in out
    code, out, _ = cli("up", LAB, "--api", url)
    assert code == 0 and "fabric unchanged" in out
    code, out, err = cli("down", "two-node-vlan", "--api", url)
    assert code == 0, err
    assert "3 containers, 4 links removed" in out
    assert nd.links == {}


def test_up_refuses_a_different_lab_with_the_same_name(server, tmp_path):
    url, _, _ = server
    assert cli("up", LAB, "--api", url)[0] == 0
    changed = json.loads(Path(LAB).read_text())
    changed["links"][0]["vlan"] = 300
    other = tmp_path / "lab.json"
    other.write_text(json.dumps(changed))
    code, _, err = cli("up", str(other), "--api", url)
    assert code == 1 and "different lab named 'two-node-vlan'" in err


def test_server_side_errors_are_printed(server):
    url, _, nd = server
    nd.available = False
    code, _, err = cli("up", LAB, "--api", url)
    assert code == 1
    assert "is ranlab-netd running? (HTTP 503)" in err


def test_unreachable_api(monkeypatch):
    monkeypatch.setenv("RANLAB_API", "http://127.0.0.1:9")  # discard port: nothing listens
    code, _, err = cli("down", "x")
    assert code == 1 and "cannot reach ranlab-api" in err

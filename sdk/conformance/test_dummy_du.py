"""The Phase 21c gate: a C++ dummy node (sdk/cpp/examples/dummy_du.cpp) reports
its stages and serves an inspector, through the real agent hub."""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

import pytest
from test_conformance import ROOT, Recorder, agenthub

DUMMY = Path(os.environ.get("RANLAB_SDK_CPP_DIR", ROOT / "build/sdk-cpp")) / "dummy_du"


def test_cpp_dummy_du_reports_stages_and_serves_an_inspector(tmp_path: Path):
    if not DUMMY.exists():
        pytest.skip(f"{DUMMY} not built; run make sdk-cpp")
    rec = Recorder()
    with agenthub.AgentHub(rec, tmp_path / "a") as hub:
        hub.open_node("lab", "du1")
        p = subprocess.Popen(
            [str(DUMMY)],
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "RANLAB_AGENT_SOCKET": str(hub.socket_path("lab", "du1"))},
        )
        try:
            rec.wait_for(
                lambda ev: ("node.stage", {"name": "cell-up", "status": "ok", "detail": {}}) in ev
            )
            stages = [(d["name"], d["status"]) for t, d in rec.events if t == "node.stage"]
            assert stages == [
                (s, st) for s in ("boot", "f1-setup", "cell-up") for st in ("running", "ok")
            ]
            rec.wait_for(
                lambda ev: any(
                    t == "node.metric" and d["name"] == "active_cells" and d["value"] == 1
                    for t, d in ev
                )
            )
            state = hub.invoke("lab", "du1", "inspector", "scheduler")
            assert state["numerology"] == 1 and 0 <= state["slot"] < 20
        finally:
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=10)
        assert p.returncode == 0
        assert "socket found" in out and "stopping" in out

"""Runs netd_scenario.py in a user + network namespace with the real ranlab-netd."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NETD = Path(os.environ.get("RANLAB_NETD_BINARY", ROOT / "build/netd-dev/ranlab-netd"))


@pytest.mark.skipif(not NETD.exists(), reason=f"{NETD} not built (make netd)")
def test_fabric_scenario(tmp_path):
    r = subprocess.run(
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            sys.executable,
            str(Path(__file__).with_name("netd_scenario.py")),
            str(NETD),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    print(r.stdout)
    print(r.stderr, file=sys.stderr)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SCENARIO OK" in r.stdout

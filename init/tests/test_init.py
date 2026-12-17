"""Behaviour tests for ranlab-init, run against the real kernel without root.

Interface tests run inside `unshare --user --map-root-user --net`, a private
network namespace where we may create dummy interfaces. The PID-1 test adds a
PID namespace, so ranlab-init really is PID 1 there.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INIT = Path(os.environ.get("RANLAB_INIT", ROOT / "build/init/ranlab-init"))
NETNS = ["unshare", "--user", "--map-root-user", "--net"]

pytestmark = pytest.mark.skipif(not INIT.exists(), reason=f"{INIT} not built (make init)")


def run(args, *, wrap=(), env=None, timeout=10):
    return subprocess.run(
        [*wrap, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, **(env or {})},
    )


def in_netns(script: str, timeout=10):
    """Runs a shell script inside a fresh user+network namespace."""
    return run(["sh", "-c", script], wrap=NETNS, timeout=timeout)


def test_usage_errors_exit_2():
    assert run([str(INIT)]).returncode == 2
    assert run([str(INIT), "--"]).returncode == 2
    assert run([str(INIT), "-t", "abc", "--", "true"]).returncode == 2
    assert run([str(INIT), "-w", "x" * 16, "--", "true"]).returncode == 2
    assert "usage:" in run([str(INIT), "--bogus"]).stderr


def test_exit_status_is_propagated():
    assert run([str(INIT), "--", "true"]).returncode == 0
    assert run([str(INIT), "--", "sh", "-c", "exit 7"]).returncode == 7


def test_command_not_found_is_127():
    r = run([str(INIT), "--", "/no/such/program"])
    assert r.returncode == 127
    assert "cannot run /no/such/program" in r.stderr


def test_waits_for_interface_then_runs():
    script = f"""
        (sleep 0.4; ip link add fh0 type dummy; ip link set fh0 up) &
        exec {INIT} -w fh0 -t 5 -- sh -c 'ip link show fh0 >/dev/null && echo started'
    """
    t0 = time.monotonic()
    r = in_netns(script)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "started"
    assert time.monotonic() - t0 >= 0.4  # it really waited
    assert "waiting for interface fh0" in r.stderr
    assert "interfaces ready after" in r.stderr


def test_ready_is_logged_even_without_waiting():
    r = in_netns(f"ip link add fh0 type dummy; ip link set fh0 up; exec {INIT} -w fh0 -- true")
    assert r.returncode == 0
    assert "interfaces ready after" in r.stderr
    assert "waiting" not in r.stderr


def test_interface_that_stays_down_times_out_with_124():
    r = in_netns(f"ip link add fh0 type dummy; exec {INIT} -w fh0 -t 1 -- echo never")
    assert r.returncode == 124
    assert "never" not in r.stdout
    assert "interface fh0 is missing or down" in r.stderr


def test_env_interface_list_needs_all_of_them():
    script = f"""
        ip link add fh0 type dummy; ip link set fh0 up
        export RANLAB_WAIT_IFACES='fh0,fh1' RANLAB_WAIT_TIMEOUT=1
        {INIT} -- echo early; echo "first=$?"
        ip link add fh1 type dummy; ip link set fh1 up
        {INIT} -- echo ok
    """
    r = in_netns(script)
    assert "first=124" in r.stdout
    assert "early" not in r.stdout
    assert r.stdout.rstrip().endswith("ok")


def test_sigterm_during_wait_exits_immediately():
    p = subprocess.Popen(
        [*NETNS, str(INIT), "-w", "fh0", "-t", "30", "--", "true"],
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(0.3)
    t0 = time.monotonic()
    p.send_signal(signal.SIGTERM)  # unshare execs, so this PID is ranlab-init
    assert p.wait(timeout=5) == 128 + signal.SIGTERM
    assert time.monotonic() - t0 < 1


def test_sigterm_is_forwarded_to_command():
    p = subprocess.Popen([str(INIT), "--", "sleep", "30"])
    time.sleep(0.3)
    t0 = time.monotonic()
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=5) == 128 + signal.SIGTERM  # sleep died of SIGTERM
    assert time.monotonic() - t0 < 1


def test_as_pid1_orphans_are_reaped():
    # The command starts a background job and exits its parent shell, leaving an
    # orphan. As PID 1, ranlab-init inherits and must reap it: no zombie remains.
    script = """
        sh -c 'sleep 0.2 & exit 0'
        sleep 0.6
        echo "pid1=$(cat /proc/1/comm)"
        echo "zombies=$(grep -l '^State:.*Z' /proc/[0-9]*/status 2>/dev/null | wc -l)"
    """
    r = run(
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--pid",
            "--fork",
            "--mount-proc",
            str(INIT),
            "--",
            "sh",
            "-c",
            script,
        ]
    )
    assert r.returncode == 0, r.stderr
    assert "pid1=ranlab-init" in r.stdout
    assert "zombies=0" in r.stdout

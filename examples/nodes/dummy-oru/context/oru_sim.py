#!/usr/bin/env python3
"""Simulated O-RU. Walks the stages declared in node.json and reports them (and a
PTP offset metric) through the ranlab SDK, then heartbeats until stopped.

Without ranlab (no agent socket) the SDK is a no-op and this still runs: the
stdout log is the same either way.
"""

from __future__ import annotations

import argparse
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import ranlab

STAGES = ["boot", "netconf-up", "ptp-locked", "carrier-active"]


def say(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S', time.gmtime())} oru-sim: {msg}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(prog="oru-sim")
    ap.add_argument("--config", default="/etc/oru.yaml")
    ap.add_argument("--stage-seconds", type=float, default=1.0)
    args = ap.parse_args()

    stop = False

    def on_term(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    node = ranlab.connect()

    # State the controller can inspect. Inspectors run on the SDK's worker thread
    # while main() keeps changing this, so every access holds the lock.
    lock = threading.Lock()
    state = {"stage": "boot", "carrier_cc": 0, "resets": 0, "ptp_offset_ns": 0.0}

    @node.inspector("carrier", ui="kv", description="Carrier and PTP state")
    def carrier() -> dict:
        with lock:
            return dict(state)

    @node.inspector("sections", ui="table", output_schema={"type": "array"})
    def sections() -> list:
        """C-Plane sections in the current slot (simulated)."""
        with lock:
            cc = state["carrier_cc"]
        return [{"section": i, "cc": cc, "prb_start": i * 68, "num_prb": 68} for i in range(4)]

    @node.action(
        "reset_carrier",
        input_schema={
            "type": "object",
            "properties": {"cc": {"type": "integer", "minimum": 0, "maximum": 7}},
            "additionalProperties": False,
        },
    )
    def reset_carrier(args: dict) -> dict:
        """Restart a component carrier."""
        with lock:
            state["carrier_cc"] = args.get("cc", 0)
            state["resets"] += 1
            resets = state["resets"]
        node.log.warn("carrier reset", cc=args.get("cc", 0))
        say(f"carrier reset (cc {args.get('cc', 0)})")
        return {"ok": True, "resets": resets}

    node.wait_connected(2)  # optional: lets the first lines see the right log level
    build = Path("/etc/oru-build").read_text().strip()
    say(f"config {args.config} ({build}); ranlab {'connected' if node.connected else 'absent'}")
    node.log.info("starting", config=args.config, build=build)
    for iface in ("fh0", "mp0"):
        r = subprocess.run(["ip", "-o", "link", "show", iface], capture_output=True, text=True)
        say(f"  {r.stdout.strip()}" if r.returncode == 0 else f"missing {iface}")
        if r.returncode != 0:
            node.log.warn("interface missing", iface=iface)

    for stage in STAGES:
        say(f"stage {stage}")
        with lock:
            state["stage"] = stage
        with node.stage_span(stage):
            time.sleep(args.stage_seconds)

    n = 0
    while not stop:
        n += 1
        offset = random.gauss(0, 15)
        with lock:
            state["ptp_offset_ns"] = round(offset, 1)
        node.metric("ptp_offset_ns", round(offset, 1), labels={"port": "fh0"})
        say(f"heartbeat {n}")
        for _ in range(50):  # 5 s, but react to SIGTERM within 0.1 s
            if stop:
                break
            time.sleep(0.1)
    say("stopping")
    node.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

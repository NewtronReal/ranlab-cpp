#!/usr/bin/env python3
"""Simulated PTP grandmaster (the demo lab's clock).

A real grandmaster (linuxptp's ptp4l) sends Announce messages that carry its
clockClass: 6 means "locked to a primary reference such as GNSS"; 7 is holdover
within spec; 248 is the default for a free-running clock. Slaves choose a master
and decide whether to trust it from these fields.

This one announces through the ranlab SDK instead of on the wire: once a second
it emits a `ptp.announce` event, which the lab file routes to the O-DU. The
`set_clock_class` action lets you degrade it from the UI and watch the O-DU react.
"""

from __future__ import annotations

import signal
import sys
import threading

import ranlab

CLOCK_ID = "02:42:ac:ff:fe:00:00:01"  # EUI-64 style, as ptp4l prints it

node = ranlab.connect()
lock = threading.Lock()
clock = {"clockIdentity": CLOCK_ID, "clockClass": 6, "priority1": 128, "domain": 24,
         "announces": 0}  # fmt: skip


@node.inspector("clock", ui="kv", description="The grandmaster's announced clock")
def clock_state() -> dict:
    with lock:
        return dict(clock)


@node.action(
    "set_clock_class",
    input_schema={
        "type": "object",
        "properties": {
            "clockClass": {
                "type": "integer",
                "minimum": 6,
                "maximum": 255,
                "description": "6 locked, 7 holdover, 248 free-running",
            },
        },
        "required": ["clockClass"],
        "additionalProperties": False,
    },
)
def set_clock_class(args: dict) -> dict:
    """Change the announced clockClass (simulate losing or regaining GNSS)."""
    new = int(args["clockClass"])
    with lock:
        old, clock["clockClass"] = clock["clockClass"], new
    level = node.log.warn if new > 7 else node.log.info
    level("clock class changed", old=old, new=new)
    return {"old": old, "new": new}


def main() -> int:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    node.stage("boot")
    node.wait_connected(5)
    node.log.info("grandmaster up", clockIdentity=CLOCK_ID, domain=24)
    node.stage("gm-ready")
    seq = 0
    while not stop.wait(1.0):
        seq += 1
        with lock:
            clock["announces"] = seq
            announce = {k: clock[k] for k in ("clockIdentity", "clockClass", "priority1", "domain")}
        node.event("ptp.announce", {**announce, "sequenceId": seq})
        node.metric("announces_sent", seq)
    node.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

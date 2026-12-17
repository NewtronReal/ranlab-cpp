#!/usr/bin/env python3
"""Simulated O-DU (the demo lab's distributed unit).

Timing comes first in a fronthaul: an O-DU must not send C-Plane or U-Plane
traffic until it is locked to a trustworthy clock. So this one waits in
`ptp-locked` (running) until the lab routes it a `ptp.announce` from the
grandmaster with clockClass <= 7, then sets up the carrier. If the grandmaster
degrades later, the stage fails and it logs a warning; when the clock comes back,
it locks again. The O-RU's warnings, routed here too, are kept as alarms.
"""

from __future__ import annotations

import random
import signal
import sys
import threading
import time

import ranlab

LOCKED_CLASSES = range(6, 8)  # 6 locked to a primary reference, 7 in holdover
LOST_AFTER_S = 5.0  # no announce for this long: the master is gone

node = ranlab.connect()
lock = threading.Lock()
sync: dict = {"locked": False, "grandmaster": None, "clockClass": None, "lastAnnounce": None,
              "announces": 0}  # fmt: skip
alarms: list[dict] = []
locked_event = threading.Event()


@node.on_event("node.event")
def on_event(ev: ranlab.Event) -> None:
    if ev.data.get("name") != "ptp.announce":
        return
    a = ev.data.get("data") or {}
    with lock:
        sync.update(grandmaster=a.get("clockIdentity"), clockClass=a.get("clockClass"),
                    lastAnnounce=time.monotonic(), source=ev.node)  # fmt: skip
        sync["announces"] += 1
    evaluate()


@node.on_event("node.log")
def on_alarm(ev: ranlab.Event) -> None:
    with lock:
        alarms.append({"from": ev.node, "level": ev.data.get("level"),
                       "message": ev.data.get("message")})  # fmt: skip
        del alarms[:-50]


@node.on_event("node.stage")
def on_peer_stage(ev: ranlab.Event) -> None:
    pass  # routed with the O-RU's logs; the stage timeline is the UI's job


def evaluate() -> None:
    """Locked if the last announce is recent and from a trustworthy clock."""
    with lock:
        last = sync["lastAnnounce"]
        fresh = last is not None and time.monotonic() - last < LOST_AFTER_S
        good = fresh and sync["clockClass"] in LOCKED_CLASSES
        changed = good != sync["locked"]
        sync["locked"] = good
        cls = sync["clockClass"]
    if not changed:
        return
    if good:
        node.log.info("PTP locked", clockClass=cls)
        node.stage("ptp-locked", "ok", {"clockClass": cls})
        locked_event.set()
    else:
        why = "no announces" if not fresh else f"clockClass {cls} is not trustworthy"
        node.log.warn("PTP lock lost", reason=why)
        node.stage("ptp-locked", "failed", {"reason": why})
        locked_event.clear()


@node.inspector("sync", ui="kv", description="PTP lock state")
def sync_state() -> dict:
    with lock:
        s = dict(sync)
    s["lastAnnounceAgeS"] = (
        None if s["lastAnnounce"] is None else round(time.monotonic() - s["lastAnnounce"], 1)
    )
    del s["lastAnnounce"]
    return s


@node.inspector("alarms", ui="table", description="Warnings routed from the O-RU")
def alarm_table() -> list:
    with lock:
        return list(alarms)


def main() -> int:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    node.stage("boot")
    node.wait_connected(5)
    routes = ", ".join(r["name"] for r in node.routes) or "none"
    node.log.info("waiting for the grandmaster", routes=routes)
    node.stage("ptp-locked", "running")
    while not stop.is_set() and not locked_event.wait(0.5):
        evaluate()  # notices a master that went quiet
    if stop.is_set():
        node.close()
        return 0
    with node.stage_span("carrier-setup"):
        time.sleep(1.0)
    node.stage("cplane-active")
    while not stop.wait(2.0):
        evaluate()
        with lock:
            locked = sync["locked"]
        if locked:
            node.metric("sync_offset_ns", round(random.gauss(0, 8), 1), labels={"port": "fh0"})
    node.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

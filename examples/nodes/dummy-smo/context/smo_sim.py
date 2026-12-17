#!/usr/bin/env python3
"""Simulated SMO: prints every event routed to it and counts alarms per node.

It never asks for events: the lab file routes them here (``streams[]``), and the
SDK calls ``on_event`` for each one, in order.
"""

from __future__ import annotations

import collections
import signal
import sys
import threading

import ranlab

node = ranlab.connect()
alarms: collections.Counter[str] = collections.Counter()
lock = threading.Lock()


@node.on_event("node.log")
def on_log(ev: ranlab.Event) -> None:
    level, message = ev.data.get("level"), ev.data.get("message")
    with lock:
        alarms[ev.node or "?"] += 1
    print(
        f"smo: ALARM {ev.node} {level}: {message} {ev.data.get('fields') or ''}".rstrip(),
        flush=True,
    )


@node.on_event("node.stage")
def on_stage(ev: ranlab.Event) -> None:
    print(f"smo: {ev.node} stage {ev.data.get('name')} {ev.data.get('status')}", flush=True)


@node.inspector("alarms", ui="table", description="Alarms received per node")
def alarm_table() -> list:
    with lock:
        return [{"node": n, "alarms": c} for n, c in sorted(alarms.items())]


def main() -> int:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    node.stage("boot")
    node.wait_connected(5)
    routes = ", ".join(r["name"] for r in node.routes) or "none"
    print(f"smo: listening (routes: {routes})", flush=True)
    node.stage("listening")
    stop.wait()
    node.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

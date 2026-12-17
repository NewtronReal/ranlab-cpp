"""Port counters from netd's capture workers, turned into rates and events.

netd reports *cumulative* counters (packets since the worker started). Once a
second the poller asks for them, and for each port works out the rates since the
last poll:

    pps = (packets_now - packets_then) / (t_now - t_then)

The time is ours (a monotonic clock), measured around the request. A counter that
went *down* means netd restarted the worker (port re-created, or netd restarted).
Then there is no rate for that interval, rather than a huge negative one.

Each changed port is published as a ``port.stats`` event (lab and node set, data
with ``iface``). An idle port is not republished every second: events are
persisted, and a lab of quiet ports would otherwise push everything else out of
the replay window. A port is published again when its counters, its state or
whether it is active change (so the "now 0 pps" after traffic stops goes out).
``latest()`` always has the current view, for the REST endpoint.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger(__name__)

TOPIC = "port.stats"


class StatsSource(Protocol):
    def capture_stats(self, lab: str | None = None) -> list[dict[str, Any]]: ...


class Publisher(Protocol):
    def publish(self, topic: str, lab: str | None, node: str | None, data: dict[str, Any]): ...


@dataclass
class _Last:
    t: float
    packets: int
    bytes: int
    drops: int
    published: tuple[int, int, bool, bool]  # (packets, drops, running, active) last sent


class PortStatsPoller:
    def __init__(
        self,
        netd: Callable[[], Any],
        bus: Publisher,
        interval: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._netd = netd  # a factory: a fresh client per poll, like the rest of the API
        self._bus = bus
        self.interval = interval
        self._clock = clock
        self._last: dict[tuple[str, str, str], _Last] = {}
        self._latest: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._failing = False

    # -- the loop -----------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="port-stats", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll_once()
                if self._failing:
                    log.info("port stats: netd answers again")
                self._failing = False
            except Exception as e:  # netd restarting, not running yet, ...
                if not self._failing:  # say it once, not once a second
                    log.warning("port stats: %s", e)
                self._failing = True

    # -- one poll -----------------------------------------------------------------------

    def poll_once(self) -> list[dict[str, Any]]:
        """Fetches, computes rates, publishes what changed; returns the published data."""
        with self._netd() as nd:
            ports = nd.capture_stats()
        now = self._clock()
        seen: set[tuple[str, str, str]] = set()
        published = []
        for p in ports:
            key = (p["lab"], p["node"], p["iface"])
            seen.add(key)
            data = self._with_rates(key, p, now)
            with self._lock:
                self._latest[key] = data
            last = self._last[key]
            # "active": a non-zero rate. When traffic stops, the counters stop
            # changing, but the rates did change (to zero), and that must go out
            # once, or a UI would show the last rate forever.
            active = data["pps"] > 0 or data["drops_per_s"] > 0
            state = (p["packets"], p["drops"], p["running"], active)
            if state != last.published:
                last.published = state
                self._bus.publish(TOPIC, p["lab"], p["node"], data)
                published.append(data)
        # Ports netd no longer captures (lab down): forget them.
        with self._lock:
            for key in set(self._latest) - seen:
                del self._latest[key]
                self._last.pop(key, None)
        return published

    def _with_rates(self, key: tuple[str, str, str], p: dict[str, Any], now: float):
        data = {k: v for k, v in p.items() if k not in ("lab", "node")}
        prev = self._last.get(key)
        rates = {"pps": 0.0, "bps": 0.0, "drops_per_s": 0.0}
        restarted = prev is not None and (p["packets"] < prev.packets or p["drops"] < prev.drops)
        if prev is not None and not restarted and now > prev.t:
            dt = now - prev.t
            rates = {
                "pps": round((p["packets"] - prev.packets) / dt, 1),
                "bps": round((p["bytes"] - prev.bytes) * 8 / dt, 1),  # bits, like link speeds
                "drops_per_s": round((p["drops"] - prev.drops) / dt, 1),
            }
        published = prev.published if prev is not None and not restarted else (-1, -1, False, False)
        self._last[key] = _Last(now, p["packets"], p["bytes"], p["drops"], published)
        data.update(rates)
        return data

    # -- reading --------------------------------------------------------------------------

    def latest(self, lab: str) -> list[dict[str, Any]]:
        """The newest data of each captured port of a lab, node and iface included."""
        with self._lock:
            return [
                {"node": node, **data}
                for (lb, node, _), data in sorted(self._latest.items())
                if lb == lab
            ]

"""Stream routes: deliver one node's events to another node (docs/design/streams.md).

A route comes from ``lab.json`` ``streams[]``::

    {"name": "ru-alarms-to-smo",
     "from": {"nodes": ["ru1"], "topics": ["node.log"]},
     "filter": {"minLevel": "warn"}, "to": {"node": "smo"}, "maxRatePerSec": 200}

Everything here runs on the agent hub's event loop. Per route:

    bus ──subscription──▶ pump_in ──filter──▶ deque (bounded, drop-oldest)
                                                 │
                    consumer's agent socket ◀── pump_out (token bucket)

* The route has its *own* bounded queue, so a slow or absent consumer costs the
  bus nothing and can't slow down producers; overflow drops the oldest event and
  is reported as a ``stream.drops`` event (at most once a second per route).
* Delivery is resumable: the consumer acks the seqs it handled; when it
  reconnects, the route replays from the event log after the last ack. Events
  are deduplicated by their global ``seq``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..store.sqlite import Event

ROUTE_QUEUE = 1000
DROP_REPORT_INTERVAL = 1.0
LEVEL_RANK = {"debug": 0, "info": 1, "warn": 2, "error": 3}


@dataclass
class Route:
    lab: str
    name: str
    to_node: str
    from_nodes: frozenset[str]
    topics: frozenset[str]
    min_level: str | None
    rate: int
    queue: deque[Event] = field(default_factory=lambda: deque(maxlen=ROUTE_QUEUE))
    acked: int = 0  # the consumer handled everything up to here
    last_enqueued: int = 0  # dedupe: anything at or below is already queued or sent
    last_sent: int = 0
    drops: int = 0  # not yet reported
    delivered: int = 0
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    sub: Any = None  # api.events.Subscription
    tasks: list[asyncio.Task[None]] = field(default_factory=list)

    @classmethod
    def from_stream(cls, lab: str, s: Any) -> Route:  # lab.models.Stream
        return cls(
            lab=lab,
            name=s.name,
            to_node=s.to.node,
            from_nodes=frozenset(s.from_.nodes),
            topics=frozenset(s.from_.topics),
            min_level=s.filter.min_level if s.filter else None,
            rate=s.max_rate_per_sec,
        )

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "from": sorted(self.from_nodes),
            "topics": sorted(self.topics),
            "minLevel": self.min_level,
            "maxRatePerSec": self.rate,
        }

    def matches(self, e: Event) -> bool:
        if e.lab != self.lab or e.topic not in self.topics or e.node not in self.from_nodes:
            return False
        if self.min_level and e.topic == "node.log":
            return LEVEL_RANK.get(str(e.data.get("level")), 0) >= LEVEL_RANK[self.min_level]
        return True

    def enqueue(self, e: Event, count_drops: bool = True) -> None:
        if e.seq <= self.last_enqueued or not self.matches(e):
            return
        if len(self.queue) == self.queue.maxlen and count_drops:
            self.drops += 1  # deque(maxlen) drops the oldest on append
        self.queue.append(e)
        self.last_enqueued = e.seq
        self.wake.set()


class TokenBucket:
    """``rate`` events per second on average, bursts of up to ``rate``."""

    def __init__(self, rate: int) -> None:
        self.rate = float(rate)
        self.tokens = float(rate)
        self.stamp = time.monotonic()

    def delay(self) -> float:
        """Seconds to wait before the next event may go (0: go now, token taken)."""
        now = time.monotonic()
        self.tokens = min(self.rate, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        if self.tokens >= 1:
            self.tokens -= 1
            return 0.0
        return (1 - self.tokens) / self.rate


class Router:
    """Owns the routes of every lab. Used only from the hub's loop."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.routes: dict[str, list[Route]] = {}

    @property
    def bus(self) -> Any:
        return self.hub._events

    def for_consumer(self, lab: str, node: str) -> list[Route]:
        return [r for r in self.routes.get(lab, []) if r.to_node == node]

    async def set_routes(self, lab: str, streams: list[Any]) -> None:
        await self.close_lab(lab)
        if not streams:
            return
        if not hasattr(self.bus, "subscribe"):
            raise RuntimeError("stream routes need the event bus (got a plain publisher)")
        start = self.bus.log.last_seq()  # a new route starts with what happens next
        routes = []
        for s in streams:
            r = Route.from_stream(lab, s)
            r.acked = r.last_enqueued = r.last_sent = start
            self._subscribe(r)
            loop = asyncio.get_running_loop()
            r.tasks = [
                loop.create_task(self._pump_in(r)),
                loop.create_task(self._pump_out(r)),
                loop.create_task(self._report_drops(r)),
            ]
            routes.append(r)
        self.routes[lab] = routes
        for r in routes:  # a consumer that is already connected starts receiving now
            if self.hub.session(lab, r.to_node) is not None:
                self.consumer_connected(r)

    async def close_lab(self, lab: str) -> None:
        for r in self.routes.pop(lab, []):
            self.bus.unsubscribe(r.sub)
            for t in r.tasks:
                t.cancel()
            for t in r.tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await t

    def _subscribe(self, r: Route) -> None:
        from ..api.events import EventFilter

        if r.sub is not None:
            self.bus.unsubscribe(r.sub)
        r.sub = self.bus.subscribe(
            EventFilter(lab=r.lab, topics=r.topics), loop=asyncio.get_running_loop()
        )

    def _replay(self, r: Route, after: int, count_drops: bool) -> None:
        """Enqueues logged events after ``after`` (subscribe first, then replay:
        anything published meanwhile is in both, and dedupe by seq drops it)."""
        while True:
            page = self.bus.log.after(after, lab=r.lab, topics=sorted(r.topics), limit=1000)
            for e in page:
                r.enqueue(e, count_drops)
            if len(page) < 1000:
                return
            after = page[-1].seq

    def consumer_connected(self, r: Route) -> None:
        """The consumer (re)connected: start again from its last ack."""
        r.queue.clear()
        r.last_enqueued = r.last_sent = r.acked
        # Overflow here re-drops events that were already counted when they were
        # dropped live (or were delivered but not acked): don't count them twice.
        self._replay(r, r.acked, count_drops=False)
        r.wake.set()

    def ack(self, lab: str, node: str, seq: int) -> None:
        for r in self.for_consumer(lab, node):
            r.acked = max(r.acked, min(seq, r.last_sent))

    async def _pump_in(self, r: Route) -> None:
        while True:
            e = await r.sub.queue.get()
            if e is None:  # the bus cut this subscription off (we fell behind)
                self._subscribe(r)
                self._replay(r, r.last_enqueued, count_drops=True)  # the log has everything
                continue
            r.enqueue(e)

    async def _pump_out(self, r: Route) -> None:
        bucket = TokenBucket(r.rate)
        while True:
            await r.wake.wait()
            r.wake.clear()
            while r.queue:
                conn = self.hub._conn(r.lab, r.to_node)
                if conn is None:
                    break  # wait for the consumer; consumer_connected() wakes us
                if (delay := bucket.delay()) > 0:
                    await asyncio.sleep(delay)
                    continue
                e = r.queue[0]
                try:
                    await self.hub._send(
                        conn.writer, {"type": "deliver", "route": r.name, "event": e.to_dict()}
                    )
                except (ConnectionError, RuntimeError):
                    break  # consumer gone; the event stays queued
                if r.queue and r.queue[0] is e:
                    r.queue.popleft()
                r.last_sent = max(r.last_sent, e.seq)
                r.delivered += 1

    async def _report_drops(self, r: Route) -> None:
        while True:
            await asyncio.sleep(DROP_REPORT_INTERVAL)
            if r.drops:
                n, r.drops = r.drops, 0
                self.hub._events.publish(
                    "stream.drops", r.lab, r.to_node, {"route": r.name, "drops": n}
                )

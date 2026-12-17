"""The event bus: persist, then fan out to live subscribers.

Guarantees:

* **Order.** Appending an event (which assigns its ``seq``) and handing it to
  subscribers happen under one lock, so every subscriber sees events in ``seq``
  order. Without that, two threads publishing at once could deliver seq 6
  before seq 5, and a client that resumes "after 6" would never see 5.
* **Persist first.** An event is in SQLite before anyone sees it, so whatever a
  client has seen can be replayed after a restart.
* **Slow consumers don't slow producers.** Each subscriber has a bounded queue.
  When it overflows, the subscription is cut (a ``None`` is queued as a
  marker); the client reconnects and replays from its last ``seq``. Delivery is
  therefore *at least once*: a client may see an event twice, and dedupes by
  ``seq``.

Publishing happens on worker threads (deploys run in the thread pool), while
subscribers live on the asyncio event loop. ``loop.call_soon_threadsafe`` is
the hand-off between the two worlds.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from typing import Any

from ..store import Event, EventLog


@dataclass(frozen=True)
class EventFilter:
    lab: str | None = None
    topics: frozenset[str] = field(default_factory=frozenset)
    node: str | None = None

    def matches(self, e: Event) -> bool:
        return (
            (self.lab is None or e.lab == self.lab)
            and (self.node is None or e.node == self.node)
            and (not self.topics or e.topic in self.topics)
        )


class Subscription:
    def __init__(self, loop: asyncio.AbstractEventLoop, flt: EventFilter, maxsize: int) -> None:
        self.loop = loop
        self.filter = flt
        self.queue: asyncio.Queue[Event | None] = asyncio.Queue(maxsize)
        self.overflowed = False

    def _offer(self, e: Event) -> None:  # runs on the event loop
        if self.overflowed or not self.filter.matches(e):
            return
        try:
            self.queue.put_nowait(e)
        except asyncio.QueueFull:
            self.overflowed = True
            while not self.queue.empty():  # make room for the marker
                self.queue.get_nowait()
            self.queue.put_nowait(None)


class EventBus:
    def __init__(self, log: EventLog, queue_size: int = 1000) -> None:
        self.log = log
        self._queue_size = queue_size
        self._subs: list[Subscription] = []
        self._lock = threading.Lock()

    def publish(self, topic: str, lab: str | None, node: str | None, data: dict[str, Any]) -> Event:
        with self._lock:
            event = self.log.append(topic, lab, node, data)
            for sub in self._subs:
                sub.loop.call_soon_threadsafe(sub._offer, event)
        return event

    def subscribe(
        self,
        flt: EventFilter,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> Subscription:
        sub = Subscription(loop or asyncio.get_running_loop(), flt, self._queue_size)
        with self._lock:
            self._subs.append(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)

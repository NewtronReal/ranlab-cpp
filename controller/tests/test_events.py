"""The event bus: ordering under concurrent publishers, filters, overflow."""

from __future__ import annotations

import asyncio
import threading

from ranlab_controller.api.events import EventBus, EventFilter
from ranlab_controller.store import Database, EventLog


def bus(queue_size: int = 1000) -> EventBus:
    return EventBus(EventLog(Database(":memory:")), queue_size=queue_size)


def test_concurrent_publishers_deliver_in_seq_order():
    b = bus(queue_size=10_000)

    async def main() -> list[int]:
        sub = b.subscribe(EventFilter())

        def worker(w: int) -> None:
            for i in range(200):
                b.publish("t", "lab", None, {"w": w, "i": i})

        threads = [threading.Thread(target=worker, args=(w,)) for w in range(8)]
        for t in threads:
            t.start()
        got: list[int] = []
        while len(got) < 1600:
            e = await asyncio.wait_for(sub.queue.get(), 5)
            assert e is not None
            got.append(e.seq)
        for t in threads:
            t.join()
        return got

    seqs = asyncio.run(main())
    assert seqs == sorted(seqs) == list(range(1, 1601))


def test_filters_by_lab_and_topic():
    b = bus()

    async def main() -> list[tuple[str, str]]:
        sub = b.subscribe(EventFilter(lab="x", topics=frozenset({"node.status"})))
        b.publish("lab.status", "x", None, {})
        b.publish("node.status", "y", "n", {})
        b.publish("node.status", "x", "n", {})
        e = await asyncio.wait_for(sub.queue.get(), 2)
        assert e is not None
        await asyncio.sleep(0.05)
        assert sub.queue.empty()
        return [(e.topic, e.lab or "")]

    assert asyncio.run(main()) == [("node.status", "x")]


def test_slow_subscriber_is_cut_off_with_a_marker():
    b = bus(queue_size=5)

    async def main() -> None:
        sub = b.subscribe(EventFilter())
        for i in range(20):
            b.publish("t", None, None, {"i": i})
        await asyncio.sleep(0.05)  # let the loop run the hand-offs
        assert sub.overflowed
        assert await sub.queue.get() is None  # the marker: reconnect and replay
        b.unsubscribe(sub)
        assert b.subscribers == 0
        assert b.log.last_seq() == 20  # nothing was lost from the log

    asyncio.run(main())

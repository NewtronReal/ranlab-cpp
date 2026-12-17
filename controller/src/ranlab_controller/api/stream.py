"""``GET /api/v1/ws``: the event stream over a WebSocket, resumable by ``seq``.

Connect with ``?after=<last seq you saw>`` (0 for everything stored), and
optionally ``lab=`` and repeated ``topic=`` filters. The server sends JSON text
messages:

* event envelopes ``{"seq", "ts", "topic", "lab", "node", "data"}``, in seq order;
* ``{"type": "gap", "after": A, "oldest": O}`` first, when events after A were
  already trimmed from the log (so the client knows it missed some);
* ``{"type": "live", "last_seq": N}`` once the replay is done and live events follow.

If the client can't keep up, the server closes with code 1013 ("try again
later") and the reason says which ``after`` to reconnect with. Reconnecting
with the last seq received never loses an event (at-least-once; dedupe by seq).

How resume avoids gaps: **subscribe first, then replay**. Events published
while the replay runs land in the subscription's queue; anything the replay
already sent is skipped by comparing seq. Replaying first and subscribing
afterwards would lose whatever was published in between.
"""

from __future__ import annotations

import asyncio
import contextlib

from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .events import EventBus, EventFilter

PAGE = 1000
TRY_AGAIN_LATER = 1013


async def stream_events(
    ws: WebSocket, bus: EventBus, after: int, lab: str | None, topics: list[str]
) -> None:
    await ws.accept()
    sub = bus.subscribe(EventFilter(lab=lab, topics=frozenset(topics)))
    # A WebSocket server only learns that the client left when it reads. Keep a
    # receive pending at all times, so a silent stream still notices a disconnect
    # (and releases its subscription) instead of waiting forever for an event.
    receiver = asyncio.create_task(_until_disconnect(ws))
    try:
        last = after
        oldest = await run_in_threadpool(bus.log.first_seq)
        if oldest is not None and oldest > after + 1:
            await ws.send_json({"type": "gap", "after": after, "oldest": oldest})

        while True:  # replay from the log
            page = await run_in_threadpool(
                bus.log.after, last, lab=lab, topics=topics or None, limit=PAGE
            )
            for e in page:
                await ws.send_json(e.to_dict())
                last = e.seq
            if len(page) < PAGE:
                break
        await ws.send_json({"type": "live", "last_seq": last})

        while True:  # live
            getter = asyncio.ensure_future(sub.queue.get())
            done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                getter.cancel()
                return  # the client went away
            event = getter.result()
            if event is None:  # overflow marker from the bus
                await ws.close(TRY_AGAIN_LATER, f"too slow; reconnect with after={last}")
                return
            if event.seq <= last:  # already sent during the replay
                continue
            await ws.send_json(event.to_dict())
            last = event.seq
    except WebSocketDisconnect:
        return
    finally:
        bus.unsubscribe(sub)
        receiver.cancel()
        with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect):
            await receiver
        if ws.application_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await ws.close()


async def _until_disconnect(ws: WebSocket) -> None:
    """Reads (and ignores) client messages until the client disconnects."""
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return

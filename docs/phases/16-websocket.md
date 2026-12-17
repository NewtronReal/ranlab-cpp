# Phase 16: the WebSocket event stream

## What was built
- `ranlab_controller/api/stream.py`: `GET /api/v1/ws?after=&lab=&topic=`. It replays
  stored events after `after`, sends `{"type":"live","last_seq":N}`, then streams live
  events. `{"type":"gap",...}` comes first when the requested history was trimmed. A
  client that can't keep up is closed with code 1013 and told which `after` to resume from.
- `EventLog.first_seq()` (to detect gaps).
- 8 tests, including one with a real `websockets` client over a real socket that
  disconnects, misses events and resumes without losing any.

## Concepts
- **WebSocket.** An HTTP request that "upgrades" into a long-lived, two-way message
  channel. The server can push events the moment they happen, which polling
  `GET /events` can't do without delay or wasted requests.
- **Subscribe first, then replay.** If the server replayed from the database and *then*
  subscribed, anything published in between would be lost. Subscribing first means
  some events may come both from the replay and from the queue; comparing `seq` with the
  last one sent drops the duplicates. A test forces this race (it publishes *during* the
  replay); with the dedupe line removed, it fails with a duplicate seq 4.
- **Resume.** The client remembers the last `seq` it saw and reconnects with
  `?after=<seq>`. With the log, that is at-least-once delivery: nothing lost, and
  duplicates are possible only around a disconnect, so clients dedupe by `seq`.
- **Gaps are said out loud.** If the log was trimmed past the client's position, the
  stream starts with a `gap` message. The client knows it must refetch state (e.g. the
  topology) instead of trusting a partial history.
- **Noticing a dead client.** A server learns that a client left only by reading from
  it. The stream keeps a `receive()` pending next to the queue `get()` (`asyncio.wait`,
  `FIRST_COMPLETED`), so a quiet stream still releases its subscription when the client
  goes away. A test checks the subscriber count returns to 0 with no events flowing.
- **Backpressure, end to end.** The bus cuts off an overflowing subscriber with a marker
  (Phase 15); the stream turns that into close code **1013 Try Again Later** with
  `reconnect with after=N` in the reason.
- **Event-loop scheduling.** `call_soon_threadsafe` callbacks run in FIFO order on the
  loop. Ten publishes from another thread may interleave with the consumer; ten
  publishes inside *one* loop callback can't.

## Problems hit
- **A hanging test.** The overflow test waited forever: publishing from the test thread
  let the server consume each event before the next, so the queue never overflowed and
  the expected close never came. Found by running each test alone under `timeout`.
  Fixes: publish inside the event loop in one callback (deterministic overflow), and
  bound the receive loop so a wrong expectation fails instead of hanging.

## Debugging
- Watch the stream: `python -m websockets ws://127.0.0.1:8080/api/v1/ws?after=0`
  (or `websocat` if installed). Add `&lab=<lab>&topic=lab.status` to filter.
- Close code 1013: the client is too slow (or stalled); reconnect with the `after`
  from the reason. 1008 or an immediate close: bad query parameters.
- Missing events after reconnect? Check the client sends the *last seq it processed*,
  and look for a `gap` message (history trimmed).
- Leaked subscriptions: the bus's `subscribers` count should drop when clients leave.
- A test that hangs: run tests one by one under `timeout 20`, and never write an
  unbounded wait in a test.

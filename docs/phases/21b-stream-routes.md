# Phase 21b: stream routes (node-to-node events)

This is the feature from the "how do nodes know whom to stream to?" question. Nodes
don't know. The lab file says, the controller routes, and the SDK delivers.

## What was built
- `agenthub/routes.py`: `Router` and `Route`. For each `lab.json` `streams[]`
  entry, events matching `from.nodes`, `from.topics` and `filter.minLevel` are
  delivered to `to.node` over its agent socket, in order, rate-limited, buffered,
  resumable.
- SDK:
  - `@node.on_event(topic)` handlers run in order on an event thread;
  - acks are sent after handling, coalesced;
  - `node.routes` comes from `hello_reply`;
  - `flush()` waits for the ack.
- Deploy checks: a package consumer must list the route's topics in `consumes`
  (`node.json`). Routes are installed *before* the containers start, so a consumer
  sees its routes in `hello_reply`.
- API:
  - `GET /api/v1/streams?lab=&route=`: the route as **Server-Sent Events**,
    resumable with `Last-Event-ID`;
  - `GET /api/v1/labs/{lab}/streams`: the routes, with `queued`, `delivered` and
    `acked`.
- Examples: `dummy-smo` (consumes `node.log` and `node.stage`, prints alarms, has an
  `alarms` inspector) and `examples/labs/smo-alarms.json`.
- **Gate:** the Docker test deploys that lab. The SMO container prints
  `ALARM ru1 warn: interface missing {'iface': 'fh0'}`, does *not* print ru1's info
  line, and prints the warning an action triggers on ru1 live.

## Concepts
- **Pub/sub with routing in the middle.** Producers publish to the bus without
  knowing who listens. A route is a standing subscription plus a filter plus a
  destination, declared in the lab file, so the wiring is reproducible like
  `links[]`.
- **Per-consumer backpressure.** Each route has its own bounded queue (1000,
  drop-oldest), a token-bucket rate limit, and a `stream.drops` report at most once a
  second. A slow SMO can only lose its own events; it can't slow ru1 or the bus.
- **Token bucket.** It holds up to `rate` tokens, refilled at `rate` per second;
  each delivery takes one. The result: bursts up to `rate`, and `rate`/s on
  average. (Test: 50 events at 20/s take ~1.5 s, because 20 go at once.)
- **At-least-once with acks.** The consumer acks the highest `seq` it *handled*,
  after the handler returns. On reconnect, the route replays from the log after
  the last ack. An event that was delivered but not yet acked when the consumer
  died comes again, so consumers dedupe by `seq`. (Exactly-once would need the
  consumer to store its position atomically with its own state.)
- **Subscribe, then replay, then dedupe by `seq`.** This is the same rule as the
  WebSocket (Phase 16), now inside the hub. A test forces the race (publish, then
  replay in the same loop step). Without the dedupe, every event arrives twice.
- **SSE vs WebSocket.**
  - SSE is one-way, plain HTTP (`text/event-stream`, `id:`/`event:`/`data:` lines),
    readable with `curl -N` or a browser `EventSource`, and has resume built in
    (`Last-Event-ID`). It suits log shippers and scripts.
  - The WebSocket is two-way and suits the UI.
- **Consent through the manifest.** A node only receives topics it declares in
  `consumes`. A misrouted lab fails at deploy with a clear message, not at runtime.

## Problems hit
- **A sabotage that passed.** With the dedupe line removed, all 7 tests still
  passed: no test created the overlap the dedupe exists for. I added a test that
  forces it on the hub's loop; it fails with the sabotage (duplicates) and passes
  without. Lesson: a passing suite proves nothing about a line until a test fails
  without it.
- **Double-counted drops.** On reconnect the route replays from the log into its
  bounded queue. Events that had already been dropped (and reported) would be
  dropped and counted again. Replay on connect no longer counts.
- **An ack lost at shutdown.** `close()` flushed reports but not the pending ack, so
  a restarted consumer got events again that it had already handled. `flush()` now
  also waits for the ack.
- **Edit anchors after reformatting.** Twice, a scripted edit failed because ruff
  had re-wrapped the code it was anchored to. The script asserts every anchor and
  writes nothing if one is missing, so a failed edit never half-applies.

## Debugging
- `GET /api/v1/labs/<lab>/streams`:
  - `queued` growing: the consumer is slow or disconnected;
  - `delivered` growing while `acked` doesn't: its handler is slow, or the
    consumer is crashing.
- `GET /api/v1/events?topic=stream.drops`: loss, per route.
- Watch a route from outside:
  `curl -N 'localhost:8080/api/v1/streams?lab=smo-alarms&route=ru-alarms-to-smo'`.
- In the consumer: `node.routes` lists what it should get. An empty list means the
  lab has no route to it, or the routes were installed after it connected (it still
  receives; the list is informational).
- "doesn't consume X": add the topic to the consumer's `node.json` `consumes`, or
  remove it from the route.

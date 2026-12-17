# Phase 26: the node view (stages, metrics, logs, inspectors, actions)

## What was built
- **`#/labs/<lab>/nodes/<node>`, the node page.** Node names in the topology link
  to it. It shows:
  - the SDK session (the badge), the stage timeline with durations, and metrics
    with sparklines;
  - **inspector panels rendered by their `ui` hint** (table, kv, timeseries, log,
    json), live by default;
  - **action forms generated from the action's input schema**;
  - the node's declared APIs, and its logs with a level filter.
- **API:**
  - `GET /api/v1/events` and `/api/v1/ws` take `node=`;
  - `/events` takes `newest=true` (the last `limit` matches, still oldest first);
  - `/events` now reads `last_seq` **before** its query, so it is a safe place to
    resume the stream from.
- **`src/node/state.ts`:** a pure reducer `(state, event) → state` that folds a
  node's events into stages, metric series, logs and the agent session.
- **`src/node/render.tsx`** (`ui`-hint renderers) and **`src/node/schemaForm.ts`**
  (JSON Schema → form fields → typed args).
- **`fake-netd.py --dry-fabric`:** accepts and records ensure/delete/teardown, so a
  real deploy runs without root. Containers really start; only veths and bridges
  are imaginary.
- **The gate** (`make web-gate`, in `make all` and CI):
  - It builds and uploads the dummy-oru and dummy-smo packages, and deploys
    smo-alarms in Docker through the real API.
  - The node page for `ru1` shows the SDK session and the `sections` **table**
    inspector with 4 rows.
  - The `reset_carrier` form runs with cc=3, and the table **follows to cc=3 by
    itself**.
  - The "carrier reset" log line, the PTP metric, and the stages all appear, every
    stage `ok`.

## Concepts
- **Reducers.** A node's state is a fold over its events: `events.reduce(reduce,
  initial)`. The same function handles history (REST) and live events
  (WebSocket). It is pure, so every rule is tested without React (a reconnect
  resets the stages; drops add up; series are keyed by name and labels and
  bounded; the log is bounded).
- **One request for history *and* position.**
  `GET /events?lab&node&newest=true&limit=1000` returns this node's recent events
  plus `last_seq`; the page streams `after=last_seq`.
  - **Ordering on the server matters.** If `last_seq` were read *after* the query,
    an event committed in between would be counted in `last_seq` but not returned,
    so a resuming client would skip it forever. The test publishes an event
    *during* the query to prove it can't happen (sabotaged: it fails).
  - The overlap the other way (an event in the list *and* on the stream) is
    harmless: the reducer drops `seq <= lastSeq`.
- **`newest`.** `ORDER BY seq DESC LIMIT n`, then reversed. "Recent history" is
  what a node page wants. With `newest=false`, a busy node would show its first
  1000 events from hours ago.
- **Push vs pull.** Stages, metrics and logs are pushed by the node (events).
  Inspectors are *pulled*: the node computes the answer when asked. So "live" for
  an inspector means polling (every 2 s). There's a guard so a slow node never
  gets a second call stacked on the first, and a checkbox to stop it.
- **Schema-driven UI.**
  - The node declares `ui="table"` and an `inputSchema`; the page needs no
    knowledge of the node.
  - Hints are *advice*: a result that doesn't fit (a "table" that isn't rows)
    falls back to JSON.
  - Forms come only from flat schemas with scalar properties. Anything richer gets
    a JSON box. A partial form generator that guesses is worse than none.
- **One validator.** The form has `noValidate`, so the browser's built-in `min`/`max`
  check doesn't race ours (`argsFrom`). Ours gives the same messages for every
  field type, and the server checks again anyway.
- **Real dependencies in the gate.** Rootless Docker, real images, the real hub
  and SDK; only netd is faked (it needs root). This caught things a unit test
  can't, such as the deploy → connect → register → catalog refetch chain.

## Problems hit
- **The browser's own validation blocked the submit** before our check ran (the
  test saw no error message). Fixed with `noValidate` (above).
- **`fakeFetch` route functions couldn't see request bodies.** They now receive
  the body text, so the invoke route can answer per inspector or action.
- **A Docker test failed after the gate ran.** `test_dummy_oru_deploys_from_its_zip`
  asserted "built exactly once", which assumed a cold cache. The gate had left the
  same digest-tagged image behind (the cache working as designed). The test now
  removes that tag first: a test must establish its own preconditions.
- **A 409 from my screenshot script:** it invoked an action before the node's SDK
  had connected. The page avoids this by design (panels appear only after the
  catalog, which follows the connect event).

## Sabotage checks (each made a test fail, then reverted)
1. Server reads `last_seq` after the query: `test_events_last_seq_is_a_safe_resume_point`.
2. The live WebSocket filter ignores `node`: `test_node_filter_applies_to_replay_and_live`.
3. No seq dedupe in the reducer: the overlap test fails.
4. Inspectors don't poll: the live-table test fails.
5. History fetched without `newest`: the page test fails.
6. A reconnect keeps the old stages: the session test fails.

## Debugging
- **"None registered" under Inspectors.** Is the SDK connected (the badge)? Then
  `GET .../nodes/<node>/apis`: SDK entries appear only while a session is up.
- **An inspector shows an error.** The message is the API's problem detail: 409
  not connected, 404 unknown name, 504 timeout, 502 the node's function raised.
  Look at the node's logs.
- **No stages or metrics.** `GET /api/v1/events?lab=<lab>&node=<node>&newest=true`.
  If it's empty, the node never reported. Check its container logs and that
  `RANLAB_AGENT_SOCKET` is set inside it.
- **Run the gate's setup by hand:** `web/scripts/live-gate.sh` shows every step.
  `fake-netd.py --dry-fabric` and `ranlab serve` work the same from a shell.

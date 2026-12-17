# Phase 21: inspectors, actions and `invoke`

## What was built
- SDK:
  - `@node.inspector(name, ui=, output_schema=)` and `@node.action(name,
    input_schema=)`.
  - Registrations go to the hub at once, and again after every reconnect.
  - Calls run on a dedicated worker thread. Results travel in a priority lane that
    is never dropped.
- Hub: `AgentHub.invoke()` sends `invoke` with a fresh id and awaits the matching
  `result` on a future, with a timeout and at most 16 calls in flight per node.
  Pending calls fail at once if the node disconnects. Each call becomes a
  `node.invoke` event (`outcome`, `ms`).
- API:
  - `POST /api/v1/labs/{lab}/nodes/{node}/invoke` with `{"kind", "name", "args",
    "timeout"}`.
  - `GET /api/v1/labs/{lab}/nodes/{node}/apis`: the catalog, merging the package's
    `apis[]` with the SDK's registrations.
- The dummy O-RU has inspectors `carrier` (kv) and `sections` (table), and an action
  `reset_carrier` with an input schema.
- **Gate:** the Docker test reads `carrier` from the running container, resets
  carrier 2, and sees the change in `sections`.

  By hand: `curl -s -XPOST localhost:8080/api/v1/labs/<lab>/nodes/ru1/invoke -H
  'content-type: application/json' -d '{"kind":"inspector","name":"carrier"}'`

## Concepts
- **Pull vs push.** Metrics and logs are *pushed* (the node decides when). An
  inspector is *pulled*: the state is serialized only when someone asks, so it
  costs nothing while nobody is looking. This fits large or expensive state, like
  a PRB map.
- **Request/response over a message stream.** One socket carries reports, heartbeats
  and calls, interleaved. Each `invoke` gets an `id`; the hub parks a *future* under
  that id, and the `result` with the same id resolves it. A result whose id nobody
  waits for (it timed out) is dropped. This is how HTTP/2, gRPC and JSON-RPC
  multiplex calls too.
- **Every wait has a timeout**, and every waiter is released when its connection
  dies. Without that, a disconnect would leave HTTP requests hanging until their own
  timeout (sabotage check: the disconnect test then gets a 504 after 5 s instead of
  an immediate 409).
- **Bounded concurrency.** At most 16 calls per node are in flight; beyond that,
  HTTP 429. A stuck node can't pile up unlimited waiting requests in the API.
- **Validate at the edge.** The controller checks action arguments against the
  action's `inputSchema` (JSON Schema) and answers 422 with every problem. The node
  never sees a bad call.
- **Thread safety is the node author's job.** Inspectors run on the SDK's worker
  thread while the node's main loop changes state. The O-RU guards its state with a
  lock; an inspector returns a *copy* (`dict(state)`), never the live object.
- **Status codes as a contract:**

  | Code | Meaning |
  | --- | --- |
  | 404 | unknown node or registration |
  | 409 | no SDK connection |
  | 422 | bad arguments |
  | 429 | busy |
  | 502 | the node's function raised, or returned something that isn't JSON |
  | 504 | the node didn't answer in time |

## Problems hit
- **A flaky test (2 of 5 runs), and a racy test, not code.** The "busy" test
  started a slow call in a thread and probed until it saw 429. Tracing with
  timestamps showed that sometimes the *probe* reached the hub first, took the only
  slot, and the slow call got the 429. Fix: the slow inspector sets an Event when it
  starts, and the test probes only after that. 12 of 12 runs pass afterwards. The
  disconnect test had the same `sleep` and got the same fix. Lesson: in concurrency
  tests, wait for a *signal*, never for time.
- **The README path was ambiguous.** `/api/v1/nodes/{node}` can't tell `ru1` in two
  labs apart. The routes are lab-scoped now, and the README was updated.
- `open(...).read()` in the simulator: ruff SIM115 (the file is never closed).
  `examples/` is linted now.

## Debugging
- `GET .../apis` shows what the node registered. An empty `sdk` part means the node
  isn't connected, or registered nothing.
- 504: the node's function is slow or blocked. Calls run *one at a time* per node
  on the SDK worker, so a slow inspector delays the next call.
- 502 with "not JSON serializable": return lists, dicts, numbers and strings (no
  sets, no custom objects).
- The call history: `GET /api/v1/events?topic=node.invoke&node=ru1`.

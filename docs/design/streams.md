# Design: stream routes (node-to-node logs and events)

Status: implemented in P21b (`agenthub/routes.py`, SDK `on_event`, `GET /api/v1/streams`).
Acks are kept in memory: after an API restart, routes start from new events.

## How nodes report today (README design)

A node never needs to know *where* to send anything. The controller mounts a per-node
Unix socket at `/run/ranlab/agent.sock`; the SDK always writes there. The socket path tells
the controller which node is talking. The controller's event bus then fans events out to
subscribers (Web UI, CLI) over `GET /api/v1/ws`, filtered by topic, lab and node.

```
ru1 SDK ──agent.sock──▶ ranlab-api event bus ──WebSocket──▶ UI / CLI
```

Only the controller and humans consume events. Nodes can't see each other's telemetry.

## Extension: nodes as consumers

Let a node (an SMO, an orchestrator, a log collector) receive other nodes' logs and events,
routed by the controller. The routes are declared in the lab file, so the wiring stays
declarative and reproducible, just like `links[]`.

```
ru1 SDK ──▶ ranlab-api bus ──┬──▶ UI / CLI (WebSocket)
                             ├──▶ external tools (SSE: GET /api/v1/streams)
                             └──▶ smo SDK (Deliver over smo's agent.sock)
```

### lab.json: who receives what

```json
"streams": [
  {
    "name": "ru-alarms-to-smo",
    "from":   { "nodes": ["ru1", "ru2"], "topics": ["node.log", "node.stage"] },
    "filter": { "minLevel": "warn" },
    "to":     { "node": "smo" },
    "maxRatePerSec": 200
  }
]
```

### node.json: what a node emits and accepts

```json
"logging":  { "level": "info" },
"consumes": ["node.log", "node.stage", "node.metric"]
```

- `logging.level` is the node's default log level. The SDK reads it from the Hello reply,
  so a node is "told through the JSON" how verbosely to log, and the lab can override it per node.
- `consumes` is what the node is willing to receive. A route whose topics aren't in
  `consumes` is a validation error at `ranlab validate` time, not a runtime surprise.

### Wire protocol additions (`proto/agent.md`)

| Message | Direction | Carries |
| --- | --- | --- |
| HelloReply | controller → node | effective log level, the node's active routes |
| Deliver | controller → node | the normal event envelope (`seq`, `ts`, `topic`, `node`, `data`) |
| Ack | node → controller | last `seq` handled (for resume after a node restart) |

### SDK (Python)

```python
@node.on_event("node.log")
def on_log(ev):
    if ev.node == "ru1" and ev.data["level"] == "error":
        node.action_call("ru1", "reset_carrier", {"cc": 0})  # later: via the controller
```

## Design rules

- **Out of band.** Delivery goes over the agent socket, never the data plane, so it still
  works when the VLAN wiring under test is broken. This matches the README rule.
- **The controller is the bus.** No Kafka/NATS in v1; the existing event bus routes. A
  `BusDriver` interface keeps the door open for NATS later.
- **Slow consumers can't hurt producers.** Each route has its own bounded queue and rate
  limit; on overflow it drops oldest and emits a `stream.drops` event.
- **Resume.** Deliveries carry the global `seq`; a node that restarts acks from where it left off.
- **No loops.** A node can't route its own topics back to itself. Cycles between nodes are
  allowed but rate-limited.
- **External consumers** use `GET /api/v1/streams?route=...` as Server-Sent Events (simple
  for `curl -N`, log shippers and scripts), alongside the existing WebSocket for the UI.

## Open questions

- Should nodes also be able to *publish custom topics* (for example `oru.alarm`)? Proposed: yes,
  namespaced as `custom.<node>.<name>`.
- Should a consumer node be able to subscribe dynamically from code, or only through `lab.json`?
  Proposed: `lab.json` only in v1, to keep labs reproducible.

# The ranlab agent protocol (version 1)

A node's SDK talks to the controller's **agent hub** (inside `ranlab-api`) over a
Unix socket. This is the contract between them; `proto/agent.schema.json` is the
same contract as a JSON Schema. Both SDKs (Python, C++) and the hub follow it, and
the tests check every message the hub sends or accepts against the schema.

## Transport and identity

- The hub listens on **one Unix stream socket per node**. On the host it lives at
  `<agent dir>/<lab>/<node>/agent.sock`; the node's directory is bind-mounted into
  the container at `/run/ranlab/`, so the SDK always connects to
  **`/run/ranlab/agent.sock`** (overridable with `RANLAB_AGENT_SOCKET`).
- **The socket identifies the node.** The hub knows which node is talking from the
  socket that accepted the connection, so the SDK sends no name and no token, and
  a node can't claim to be another node: it can only reach its own socket.
- Host side, the agent dir is `$RANLAB_AGENT_DIR`, else `$XDG_RUNTIME_DIR/ranlab/agents`,
  else `/tmp/ranlab-<uid>/agents`. Directories are 0700 above the per-node level, so
  other host users can't reach the sockets; the socket itself is 0666 so any uid
  *inside* the container can connect.
- A Unix socket path is limited to 107 bytes (`sun_path` is 108 with the NUL). The
  hub refuses a lab whose paths would be longer.
- No socket (not running under ranlab): the SDK becomes a no-op.

## Framing

The same as `proto/netd.md`: every message is a 4-byte big-endian length, then that
many bytes of UTF-8 JSON (one object). Maximum payload 1 MiB; a larger length is a
protocol error and the connection is closed.

## Session

```
node                                hub
 │ ── hello ───────────────────────▶ │  first frame, always
 │ ◀────────────────── hello_reply ─ │  lab, node, log level, routes
 │ ── stage / metric / log / event ▶ │  any number, any order
 │ ── register ────────────────────▶ │  inspectors and actions (Phase 21)
 │ ◀─────────────────────── invoke ─ │  (Phase 21)
 │ ── result ──────────────────────▶ │
 │ ◀─────────────────────── deliver ─ │  routed events (Phase 21b)
 │ ── ack ─────────────────────────▶ │
 │ ◀──── heartbeat ────▶             │  both ways, every 10 s
```

- **`hello` must be first.** Anything else first gets an `error` frame
  (`code: "HELLO_REQUIRED"`) and the connection is closed.
- **One session per node.** A new connection on the same socket replaces the old
  one (the node restarted): the old connection is closed.
- **Errors** are `{"type": "error", "code": ..., "message": ...}`. After an error
  the hub closes the connection when the error is fatal (`HELLO_REQUIRED`,
  `PROTOCOL`, `BAD_FRAME`); for `BAD_MESSAGE` it keeps the session.
- **Liveness.** Both sides send `heartbeat` every 10 s. The hub considers a node gone
  when the connection closes (EOF is immediate on a Unix socket when the process
  dies), so heartbeats mainly carry the SDK's queue `drops` counter.

## Messages

Every message has `"type"`. Node → hub:

| type | fields | meaning |
| --- | --- | --- |
| `hello` | `protocol` (1), `sdk` ("python"/"cpp"/...), `version`, `pid` | start of session |
| `stage` | `name`, `status` (`pending`/`running`/`ok`/`failed`), `detail` (object, optional) | lifecycle step |
| `metric` | `name`, `value` (number), `labels` (string map, optional) | a measurement |
| `log` | `level` (`debug`/`info`/`warn`/`error`), `message`, `fields` (object, optional) | a log line |
| `event` | `name`, `data` (object, optional) | a custom event |
| `register` | `inspectors`, `actions`: lists of `{name, description?, ui?, inputSchema?, outputSchema?}` | what can be invoked |
| `result` | `id`, `ok`, `result` or `error` | answer to `invoke` |
| `ack` | `seq` | last delivered event handled |
| `heartbeat` | `drops` (messages the SDK dropped since the last heartbeat) | liveness |

Hub → node:

| type | fields | meaning |
| --- | --- | --- |
| `hello_reply` | `protocol`, `lab`, `node`, `logLevel`, `routes` (the stream routes *to* this node: `name`, `from`, `topics`, `minLevel`, `maxRatePerSec`) | session accepted |
| `invoke` | `id`, `kind` (`inspector`/`action`), `name`, `args` | call a registration |
| `deliver` | `route`, `event` (the event envelope: `seq`, `ts`, `topic`, `lab`, `node`, `data`) | a routed event |
| `heartbeat` | — | liveness |
| `error` | `code`, `message` | see above |

Optional fields may be omitted. Unknown fields are ignored by both sides (so a
newer SDK can add fields without breaking an older hub); unknown `type`s get a
`BAD_MESSAGE` error and the session continues.

## Stream routes (deliver / ack)

`lab.json` `streams[]` routes events from some nodes to another node. The hub
sends each matching event as `deliver`, in `seq` order per route, at most
`maxRatePerSec` per route. The node answers with `ack` carrying the highest
`seq` it has *handled* (acks may be coalesced: one ack covers everything before
it). When the node reconnects, delivery resumes after its last ack, so an event
can arrive twice around a reconnect (at-least-once): dedupe by `seq`. Each route
buffers at most 1000 events while the node is slow or away; older ones are
dropped and reported as a `stream.drops` event.

## Events the hub publishes

Every accepted message becomes an event on the controller's bus (and so on
`/api/v1/events` and `/api/v1/ws`), with the lab and node taken from the socket:

| message | topic | data |
| --- | --- | --- |
| connect (after hello) | `node.agent` | `{"state": "connected", "sdk", "version", "pid"}` |
| disconnect | `node.agent` | `{"state": "disconnected", "reason"}` |
| `stage` | `node.stage` | `{"name", "status", "detail"}` |
| `metric` | `node.metric` | `{"name", "value", "labels"}` |
| `log` | `node.log` | `{"level", "message", "fields"}` |
| `event` | `node.event` | `{"name", "data"}` |
| `register` | `node.registry` | `{"inspectors", "actions"}` |
| `heartbeat` with drops > 0 | `node.agent` | `{"state": "drops", "drops"}` |
| `invoke` finished | `node.invoke` | `{"kind", "name", "outcome", "ms"}` |
| route overflow | `stream.drops` (node = the consumer) | `{"route", "drops"}` |

## Versioning

`protocol` is an integer. The hub accepts exactly the versions it implements (now
`1`) and answers others with `PROTOCOL` and closes. Adding optional fields or new
message types doesn't change the version; changing the meaning of a field does.

# The ranlab-netd protocol (version 1)

`ranlab-api` (unprivileged) asks `ranlab-netd` (privileged) to change the lab
fabric. This document is the contract between them; `proto/netd.schema.json`
is the same contract as a JSON Schema, and the Python tests check requests
against it.

## Transport

- A Unix stream socket, default `/run/ranlab/netd.sock` (`ranlab-netd --socket PATH`).
- Access: the kernel reports the connecting process's uid (`SO_PEERCRED`). netd
  serves root, its own uid, and uids given with `--allow-uid`; anyone else gets
  one `EACCES` error frame and is disconnected. File permissions on the socket
  (0660) are a second, independent check.

## Framing

Every message, in both directions, is one frame:

```
+-------------------------------+-----------------------------+
| length: uint32, big-endian    | payload: `length` bytes of  |
| (payload only, not itself)    | UTF-8 JSON, one object      |
+-------------------------------+-----------------------------+
```

The maximum payload is 1 MiB. A larger length is a protocol error: netd closes
the connection (it can't find the next frame boundary any more).

Why a length prefix: a stream socket delivers bytes, not messages. One `recv()`
may return half a request or two of them. The prefix tells the reader exactly
where each message ends, without scanning for a delimiter.

## Requests and responses

Request:

```json
{"id": 7, "op": "ensure_port", "args": { ... }}
```

Success:

```json
{"id": 7, "ok": true, "result": { ... }}
```

Failure:

```json
{"id": 7, "ok": false, "error": {"code": "EPERM", "errno": 1, "message": "..."}}
```

- `id` is chosen by the client and echoed back. netd answers requests on one
  connection in order.
- `code` is the errno name, `errno` its number, `message` human readable text
  (including the kernel's extended-ACK text when there is one).
- Protocol-level problems use `EINVAL` (bad request) and `ENOSYS` (unknown op).

## Naming: the API never names interfaces

Requests carry *lab-level* names (`lab`, `switch`, `node`, `iface`). netd derives
interface names itself (`rlbr-<hash>`, `rl<hash>`) and writes the alias
`ranlab:<lab>/<switch>` or `ranlab:<lab>/<node>/<iface>`. So even a compromised
API cannot ask netd to touch `eth0`: there is no field to put it in.

Name rules: `lab`, `switch`, `node` match `^[a-z]([a-z0-9-]{0,30}[a-z0-9])?$`;
`iface` (the name inside the node) matches `^[a-zA-Z][a-zA-Z0-9_.-]{0,14}$`.

## Operations

Every operation is idempotent. `changed` in a result says whether anything was
actually modified, so "run `up` twice" can be checked to do nothing the second time.

### `hello`
Args: none. Result: `{"protocol": 1, "version": "...", "capabilities": {"net_admin": bool, "sys_admin": bool, "sys_ptrace": bool, "net_raw": bool}}`.
Capabilities are netd's *effective* ones; the API uses them to explain failures.

### `ensure_switch`
Args: `lab`, `switch`. Creates the bridge (VLAN filtering on, no default VLAN),
sets its alias and brings it up. Result: `{"name": "rlbr-...", "changed": bool}`.

### `delete_switch`
Args: `lab`, `switch`. Result: `{"name", "changed"}`.

### `ensure_port`
Args:

| field | type | |
|---|---|---|
| `lab`, `node`, `iface`, `switch` | string | |
| `pid` | integer > 1 | a process in the node's network namespace (the container's PID) |
| `mtu` | integer 68-65535 | default 1500 |
| `mode` | `"access"` or `"trunk"` | |
| `vlan` | integer 1-4094 | access only |
| `vlans` | array of 1-4094, unique, non-empty | trunk only |
| `state` | `"up"` or `"down"` | default `"up"`; the host end's admin state |

Creates the veth if missing (node end named `iface`, inside the pid's namespace),
attaches it to the switch, makes its VLANs exactly as given (read back first, only
changed when different) and sets the state. netd refuses a `pid` whose network
namespace is netd's own (that would put interfaces on the host).
Result: `{"name": "rl...", "changed": bool}`.

### `ensure_impairment`
Args: `lab`, `node`, `iface`, and any of `delay_us` (0-60000000), `jitter_us`
(0-60000000), `loss_pct` (0-100), `rate_mbit` (0-1000000). Makes the port's host
end have exactly this `tc netem` root qdisc: it delays, jitters, drops and
rate-limits traffic going **to** the node. Fields left out are 0; all 0 removes the
impairment (back to the kernel's default qdisc). Read back first: `changed` is
false when the port already has these settings. `ENOENT` when there is no such
port. Result: `{"name", "changed"}`.

### `delete_port`
Args: `lab`, `node`, `iface`. Result: `{"name", "changed"}`.

### `list`
Args: `lab` (optional). Result: `{"links": [{"name", "alias", "kind", "master", "up", "mtu"}]}`,
only links whose alias starts with `ranlab:` (and `ranlab:<lab>/` when `lab` is given).
`master` is the bridge's name, or `""`.

### `teardown`
Args: `lab`. Deletes every link whose alias starts with `ranlab:<lab>/`, ports first,
then bridges. Result: `{"deleted": ["rl...", "rlbr-..."]}`. Used by `ranlab down`, so a
lab can be removed even when its lab file is gone.

### `capture_start`
Args: `lab`, `node`, `iface`. Starts capturing the port's host end: an AF_PACKET
socket with a TPACKET_V3 ring, read by its own thread (needs `CAP_NET_RAW`). Only a
port netd created, with the exact alias, can be captured. Idempotent: `changed` is
false when a worker is already running; a worker that stopped (its port was deleted
and made again) is replaced. Result: `{"name", "changed"}`. `ENOENT` when there is
no such port.

### `capture_stop`
Args: `lab`, `node`, `iface`. Result: `{"name", "changed"}`. `delete_port` and
`teardown` stop the captures of what they delete.

### `capture_stats`
Args: `lab` (optional). Counters are cumulative since the worker started; rates are
the API's job. Directions are from the node's point of view (`from_node` is what
the host end received). Result:

```json
{"ports": [{
  "name": "rl3fa91c02", "lab": "x", "node": "ru1", "iface": "fh0",
  "running": true, "error": "",
  "packets": 1200, "bytes": 96000, "drops": 0,
  "from_node": {"packets": 600, "bytes": 48000},
  "to_node": {"packets": 600, "bytes": 48000},
  "vlans": {"0": {"packets": 4, "bytes": 240}, "100": {"packets": 1196, "bytes": 95760}},
  "ethertypes": {"0x0806": {"packets": 4, "bytes": 240}, "0xaefe": {"packets": 1196, "bytes": 95760}}
}]}
```

`vlans` key `"0"` is untagged; the EtherType is the one *inside* any VLAN tag, and
`0x0000` counts frames with an 802.3 length instead of a type. `drops` are frames
the kernel could not put in the ring because netd was behind. `running` false with
an `error` means the interface is gone. `pcap` is `{"bytes", "segments", "error"}`
for the port's pcapng ring, or `null` when netd keeps no rings.

### `capture_window`
Args: `lab`, `node`, `iface`. The port's pcapng ring. Result:
`{"name", "segments": [{"bytes": n}, ...]}`, oldest first, **and one open file
descriptor per segment attached to the response** (`SCM_RIGHTS` ancillary data on
the frame's first byte). Read `bytes` bytes of each from offset 0 (`pread`). Those
bytes are complete pcapng records; the file may already have more. The segments
concatenate into one valid pcapng file (each starts its own section). The client
owns the descriptors and must close them. A segment that rotation deletes stays
readable through its descriptor. Errors: `ENOENT` (port not captured), `ENODATA`
(netd runs without rings).

Rings live in `--capture-dir` (default: `capture/` next to the socket), one
directory per port (`<dir>/rl.../seg-NNNNNN.pcapng`, 0700/0600), at most 4 × 4 MiB
per port. `capture_stop`, `delete_port` and `teardown` delete them.

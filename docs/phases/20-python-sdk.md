# Phase 20: the Python SDK

## What was built
- `sdk/python/` (package `ranlab`, standard library only, Python ≥ 3.9):
  - `connect()`;
  - `stage()` and `stage_span()`;
  - `metric()` and `event()`;
  - `log.debug/info/warn/error()`;
  - `flush()` and `close()`;
  - the properties `connected` and `dropped`.
- Packages: a manifest with `"sdk": {"language": "python"}` gets the installed SDK
  added to its zip at `<build context>/ranlab/`. The source directory is untouched,
  and a package that ships its own copy keeps it.
- `examples/nodes/dummy-oru`: the simulator is now Python. It reports its four
  stages through `stage_span` and sends a PTP-offset metric with each heartbeat.
- **Gate:** the Docker test builds the dummy O-RU from its zip, deploys it with a
  real agent hub, and sees `boot → … → carrier-active`, each `running` then `ok`,
  arrive as `node.stage` events.
- 9 SDK tests, run against the *real* hub. The SDK and hub check each other.

## Concepts
- **Never block the caller.** Every SDK call only appends to an in-memory queue
  under a short lock and returns. A background *sender* thread owns the socket. If
  the hub is slow, gone or mute, the caller doesn't notice: a test calls `metric()`
  10 000 times against a socket that never answers, and it takes well under 1 s.
- **Bounded queue, drop-oldest.** Memory can't grow without limit. When the queue is
  full, the *oldest* message goes, because newer data is worth more for live
  monitoring. Drops are counted, and the count rides on the next `heartbeat`, so the
  controller publishes `node.agent {state: drops}`: the loss is visible, not silent.
  (Test: 50 messages into a queue of 10 while disconnected, then 40 drops reported
  and values 40–49 delivered in order.)
- **Batching.** The sender takes everything queued at once and writes it with one
  `sendall`. Fewer syscalls under load, and ordering is kept.
- **Reconnect with exponential backoff** (50 ms doubling up to 5 s). A hub restart
  costs nothing: the socket path is the same, the SDK reconnects and sends hello
  again. Messages that failed to send go back to the *front* of the queue.
- **Two threads per connection.** The sender writes. A reader handles what the hub
  sends: heartbeats, errors, and later `invoke` and `deliver`. When the reader sees
  EOF, it tells the sender to reconnect.
- **No-op mode.** No socket file at `connect()` means every call returns at once.
  The same node image runs outside ranlab.
- **Log level from the controller.** `hello_reply.logLevel` comes from the lab file
  or the package default. Lines below it are dropped *in the node*, before they are
  queued.
- **Context managers.** `stage_span` reports `running` on entry, `ok` on a clean exit,
  and `failed` with the error on an exception, which it re-raises (never swallows).
- **`from __future__ import annotations`.** Annotations stay strings and are never
  evaluated, so `str | None` in annotations works on 3.9. Runtime expressions (such
  as `Message = dict[str, Any]`) must still be 3.9-valid. `sdk/python/ruff.toml` sets
  `target-version = "py39"` to enforce it.

## Problems hit
- **Built on main by mistake.** I staged a file deletion before creating the phase
  branch. Nothing was committed, so `git switch -c phase/20-python-sdk` carried the
  work over. Habit: create the branch first.
- **The simulator lost its exec bit.** A new file written with `cat >` is 0644. The
  zip keeps modes, the image ran `/usr/bin/oru-sim`, and the start would have
  failed. `chmod +x`. The test asserts the executable set.
- **Lint at two Python versions.** The repo targets 3.12 and the SDK 3.9: a nested
  ruff config extends the root one.
- **Sabotage check:** switching to drop-*newest* fails the drops test (it receives
  0–9 instead of 40–49).

## Debugging
- Is the node talking? `connected` is False: does `ls -la /run/ranlab/` in the
  container show `agent.sock`? (No socket means no-op mode.)
- `ranlab: cannot connect ... Permission denied` on stderr: on SELinux hosts the
  container needs `label=disable` (Phase 19).
- Missing reports: check the `drops` events (queue too small for the burst?
  `connect(queue_size=...)`), and remember that log lines below the lab's level are
  filtered in the node.
- Call `node.flush()` before exiting short-lived scripts, or use `with
  ranlab.connect() as node:`; otherwise queued messages die with the process.

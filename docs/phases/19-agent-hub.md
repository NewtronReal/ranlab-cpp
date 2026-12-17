# Phase 19: the agent protocol and the agent hub

## What was built
- `proto/agent.md` and `proto/agent.schema.json`: the SDK ↔ controller contract.
  - The session: hello first, then reports, register/invoke/result, deliver/ack.
  - Error codes, heartbeats, versioning.
  - The events the hub publishes.
- `ranlab_controller/agenthub/`:
  - `frames.py`: async length-prefixed JSON, the same framing as netd.
  - `messages.py`: runtime checks for node → hub messages.
  - `hub.py`: `AgentHub`, which listens on one Unix socket per node and turns
    what nodes report into bus events (`node.agent`, `node.stage`, `node.metric`,
    `node.log`, `node.event`, `node.registry`).
- Deployment:
  - `reconcile.up` opens each node's socket with its log level: lab file first,
    then the package default, then `info`.
  - `container_spec` mounts the node's directory at `/run/ranlab`.
  - `reconcile.down` closes the lab's sockets.
  - `ranlab serve` starts the hub, and reopens the sockets of labs that were
    deployed before a restart.
- Tests:
  - 16 hub tests over real sockets. Every frame the hub sends is validated against
    the schema.
  - 6 wiring tests, including a real container that connects through its mounted
    socket and reports a stage.

## Concepts
- **Socket-path identity.** The hub binds one listener per node, so the *listener*
  that accepted a connection says who is talking. Nothing the node sends can change
  that (a test sends `"node": "du1"` on ru1's socket and is still ru1). There are
  no tokens to leak, rotate or bake into images.
- **Bind-mount the directory, not the socket.** A bind mount pins an inode. When the
  hub restarts, it creates a *new* socket (a new inode) at the same path. A
  container that mounted the old socket file would keep pointing at the dead one;
  a container that mounted the directory sees the new one.
- **Stale sockets.** A crashed process leaves its socket file behind, and the next
  `bind()` fails with `EADDRINUSE`. The hub removes the old file, but only if
  `lstat` says it really is a socket, and never anything else.
- **`sun_path` is 108 bytes.** Unix socket paths are limited to 107 characters plus
  the NUL. Lab and node names are up to 32 characters each, so the base directory
  must be short. The hub checks and refuses with a clear message.
- **Permissions in layers:**
  - the base and lab directories are 0700, so other host users can't reach any
    socket;
  - the node directory is 0755 and the socket 0666, so any uid *inside* the
    container can connect.
- **A protocol state machine.**
  - `hello` must come first (or within 10 s).
  - The version is checked exactly.
  - A malformed *message* gets `BAD_MESSAGE` and the session goes on; a broken
    *frame* means the stream can't be trusted, so `BAD_FRAME` ends the connection.
  - A reconnect replaces the old session, and the old one's disconnect is
    published exactly once, *before* the new connect, so a UI's state machine ends
    in the right state.
- **Forward compatibility.** Unknown fields are ignored, so a newer SDK can add
  fields without breaking an older hub; unknown types get an error.
- **A hub with its own event loop.** The hub runs `asyncio` in a dedicated thread.
  Request threads call it through `run_coroutine_threadsafe(...).result()`. It
  publishes to the bus, whose `publish` is already thread-safe (Phase 15).

## Problems hit
- **SELinux blocks the socket.** On this Fedora host (enforcing), a container got
  `EACCES` connecting to the socket, as root and as uid 1234 alike.
  - Isolated step by step: relabeling the file (`:z`, which made it
    `container_file_t`) didn't help; `--security-opt label=disable` did.
  - The reason: for Unix sockets, SELinux also checks `connectto` against the
    *serving process's* type (`unconfined_t` here), not only the file's label.
  - Fix: when SELinux is enforcing (`/sys/fs/selinux/enforce`), node containers that
    get a socket run with `label=disable`. `RANLAB_AGENT_SELINUX=keep` opts out.
  - The stricter alternative (later): a policy module that allows `container_t` to
    `connectto` the API's domain.
- **Adding a field changes every digest.** `security_opt` joins the digest only when
  set, so existing containers don't suddenly look drifted. A test recomputes the old
  digest to prove it.
- **A vacuous test, caught by review:** "`security_opt` not in the digest string" can
  never fail (the digest is hex). It was replaced by the recomputation above.
- **Sabotage check:** without the once-only guard in `_end`, the reconnect test fails
  (a duplicate disconnect event).

## Debugging
- Where are the sockets? `ls -la $XDG_RUNTIME_DIR/ranlab/agents/<lab>/<node>/`
  (or `$RANLAB_AGENT_DIR`). A missing socket means the lab isn't open in the hub
  (deployed? API restarted? check the `ranlab serve` log).
- Inside a node: `ls -la /run/ranlab/`. Then a 6-line Python client (see
  `CLIENT` in `test_agenthub_wiring.py`) checks the hello by hand.
- `EACCES` from a container: run `getenforce`. If it says Enforcing, check that the
  container has `label=disable` (`docker inspect -f '{{.HostConfig.SecurityOpt}}'`).
- Watch what the hub publishes:
  `curl 'localhost:8080/api/v1/events?topic=node.agent&topic=node.stage'`.
- `HELLO_REQUIRED`: the SDK sent something before hello, or nothing for 10 s.
  `BAD_FRAME`: a length prefix that doesn't match (often writing JSON without the
  4-byte header).

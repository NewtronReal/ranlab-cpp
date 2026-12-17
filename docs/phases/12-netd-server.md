# Phase 12: netd as a server, and `ranlab up` / `ranlab down`

## What was built
- **Protocol** `proto/netd.md` + `proto/netd.schema.json`: length-prefixed JSON over a
  Unix socket; ops `hello`, `ensure_switch`, `delete_switch`, `ensure_port`,
  `delete_port`, `list`, `teardown`.
- **netd reads state** (`netlink/attr.*`, `Socket::dump`, `netfab/inventory.*`): link
  dumps and per-port VLAN dumps.
- **netd server** (`ipc/frame.*`, `server/handlers.*`, `server/server.*`): one-thread
  `poll()` loop, `SO_PEERCRED` access control, `signalfd` shutdown, `--allow-uid`.
- **Python** `ranlab_controller.netd.NetdClient`, `ranlab_controller.reconcile`
  (`up`, `down`), init wrapping (`runtime/init.py`), and `ranlab up` / `ranlab down`
  driving everything.
- **Tests**: 11 new C++ unit tests (framing, validation), 3 inventory integration tests,
  8 client tests against a misbehaving fake server, 10 reconciler tests (every request
  checked against the JSON Schema), and a 14-check scenario with the real netd.
- nlohmann/json 3.12.0, pinned by SHA-256 after checking its PGP signature.

## Concepts

**Privilege separation, made concrete.** The API holds no capabilities. netd holds
them but accepts only lab-level names: it computes every interface name itself, so
there is no request field that could name `eth0`. A test checks that an extra
`host_name` field is rejected. netd also refuses a `pid` whose network namespace is
its own; otherwise `pid` = any host process would put interfaces on the host.

**Framing.** TCP and Unix stream sockets carry bytes, not messages: one `recv()` may
return half a frame or two frames. A 4-byte big-endian length in front of each JSON
payload tells the reader where messages end. `FrameReader` is tested with data
arriving one byte at a time and with three frames in one read. The Python client loops
in `_recv_exact` for the same reason. Big-endian ("network byte order") means the
most significant byte comes first on every CPU.

**Who is calling?** `getsockopt(SO_PEERCRED)` returns the uid/pid of the connecting
process, as recorded by the kernel; the client can't fake it. netd serves root, its
own uid, and `--allow-uid` uids. The socket file is also created 0660 (via `umask`),
which is a second, independent check.

**Event loop.** `poll()` waits on the listening socket, every client, and a `signalfd`.
SIGTERM is just another readable fd, so shutdown is orderly: close clients, `unlink`
the socket. One thread on purpose: `setns()` changes the *calling thread's* namespace,
and with one thread nothing else can run while netd is briefly inside a node.

**Reading netlink.** `NLM_F_DUMP` asks for "all of them". The reply comes in several
datagrams, each with many `RTM_NEWLINK` messages, and ends with `NLMSG_DONE`. A 300-link
test makes sure the multi-part path works. Bridge VLANs need `AF_BRIDGE` plus
`IFLA_EXT_MASK = RTEXT_FILTER_BRVLAN`, otherwise the kernel leaves them out.

**Declarative reconciliation.** `ensure_port` reads what exists, compares it with
what is wanted, and changes only the difference, reporting `changed`. Results:
- a second `up` changes nothing (the scenario checks this);
- someone running `bridge vlan add` by hand is **drift**; the next `up` repairs
  exactly that port (also checked);
- a crash halfway through `up` is fixed by running `up` again.

This is the same loop Kubernetes controllers run.

**Order matters.** `up` asks netd `hello` before touching Docker, so "netd isn't
running" costs nothing. `down` removes containers first. Their namespaces die, and the
node ends of the veths go with them. Then `teardown` removes what's left, found by
alias, so `down` works even without the lab file.

**ranlab-init joins in.** With a static `ranlab-init` available (`make init-static`),
each container's entrypoint becomes `/ranlab/init -w <its lab ifaces> -- <command>`.
When the node gives no command, the image's own `ENTRYPOINT + CMD` are looked up.
`is_static_elf()` reads the ELF program headers and rejects binaries with `PT_INTERP`
(the dynamic loader request), which would fail inside the container.

**Trust in dependencies.** The nlohmann/json tarball has no published checksum. Its
`.asc` PGP signature was verified against Niels Lohmann's key (fingerprint
`7971 67AE 41C0 A6D9 232E 4845 7F3C EA63 AE25 1B69`), then the SHA-256 was pinned in
CMake. From then on, any different file fails the build.

## Problems hit
- **A flaky test, found by repetition.** The drift step failed about one run in three.
  Running it six times with `ip neigh` printed showed the cause: after the "blocked"
  ping, `a`'s ARP entry for 10.0.100.3 stays `INCOMPLETE`, and Linux retries ARP only
  once per second (`retrans_time`). The next 1-second ping sometimes ended before the
  retry. Not a netd bug, but stale state in the test. Fix: `ip neigh flush to <ip>`
  before each ping, also applied to the C++ VLAN test and `fabric-by-hand.sh`, which
  had the same latent race. Then 10/10, 5/5, 3/3.
- **Namespace destruction is asynchronous.** After killing a node, its veth can exist
  for a moment longer, because the kernel cleans up namespaces in a work queue. So
  teardown sometimes found ports that were about to vanish; `delete_link` treats
  `ENODEV` as success, so both orders work.
- A script edit failed on a stale anchor (ruff had reflowed the function). The
  edit script checks every anchor before writing, so nothing half-applied.
- `fh-smoke.json` uses package nodes (Phase 17); the trunk test uses an inline lab.
- Stale README lines from before ADR 0003 (libmnl, protobuf, libpcap) were corrected.

## Debugging
- Is netd up, and with which capabilities? Its first log line says, e.g.
  `listening on /run/ranlab/netd.sock (capabilities: net_admin=yes sys_admin=yes sys_ptrace=yes)`.
  Missing `sys_admin`/`sys_ptrace` means ports into Docker containers will fail with EPERM.
- Talk to netd by hand (from Python):
  ```python
  from ranlab_controller.netd import NetdClient
  NetdClient("/run/ranlab/netd.sock").list()
  ```
- Every request is logged: `uid 1000 ensure_port lab=x node=ru1 iface=fh0 -> ok (changed)`.
- `EACCES ... may not use ranlab-netd`: run netd with `--allow-uid $(id -u)`.
- `another ranlab-netd is already listening`: one is running; a *stale* socket file
  from a crash is removed automatically.
- `ENOENT ... switch does not exist; ensure_switch first`: a port was requested before
  its switch (the reconciler always does switches first).
- Map interface names back to labs: `ip -d link show | grep -B1 'alias ranlab:'`.
- A test that fails "sometimes": run it 10 times, print the state it depends on at
  the moment of failure, and look for leftovers from the previous step.

# Phase 22: capture on every port (TPACKET_V3) and `port.stats`

## What was built
- **netd `capture/`.**
  - `counters.*`: a frame classifier (VLAN and EtherType, with the tag either in
    the bytes or in metadata) and per-port counters: total, `from_node`/`to_node`,
    by VLAN, and by EtherType.
  - `worker.*`: one `capture::Worker` per port, an AF_PACKET socket with a
    TPACKET_V3 ring and its own thread.
- **netd ops.**
  - `capture_start`, `capture_stop` and `capture_stats` (in `proto/netd.md` and
    the schema).
  - `delete_port` and `teardown` stop the captures of what they delete.
  - `hello` reports `net_raw`.
- **Controller.**
  - `up` starts capture on every port right after `ensure_port`.
  - `CAP_NET_RAW` is now required, and the setcap hint includes it.
  - `portstats.PortStatsPoller` turns cumulative counters into rates once a
    second and publishes `port.stats` events.
  - `GET /api/v1/labs/{lab}/ports` returns the current view.
- **Gate (in the fabric scenario, real netd).** Pings move the counters. d's trunk
  counts VLAN 200, and c's access port sees the same frames untagged as IPv4. a's
  port never carries VLAN 200. `down` leaves no capture behind.

## Concepts
- **AF_PACKET.** A socket that sees whole Ethernet frames, below IP. It needs
  `CAP_NET_RAW`, because it sees everyone's traffic on that interface.
- **Bind before you receive.** A packet socket opened with `ETH_P_ALL` starts
  receiving from *every* interface at once. Open it with protocol 0 (receives
  nothing), set up the ring, then `bind()` with `ETH_P_ALL` *and* the ifindex.
  Without this, the first frames in the ring can be from other interfaces.
- **TPACKET_V3 ring.** `PACKET_RX_RING` plus `mmap` gives memory shared with the
  kernel, cut into blocks (here 8 × 1 MiB).
  - The kernel fills a block, then sets `TP_STATUS_USER`. We walk its packets
    (`tp_next_offset`) and set `TP_STATUS_KERNEL` back.
  - There is no system call per packet and no copy. A block is handed over when it
    is full, or after `tp_retire_blk_tov` (100 ms), so quiet ports still report.
- **Memory ordering with the kernel.** The status word is shared memory. Read it
  with *acquire*, so we see the packet bytes written before it. Write it with
  *release*, so we are done reading before the kernel reuses the block. This is
  the same idea as the SDK's lock-free queue, with the kernel as the other thread.
- **VLAN offload.** On veths the kernel usually *removes* the 802.1Q tag and keeps
  it in metadata (`TP_STATUS_VLAN_VALID`, `tp_vlan_tci`). The bytes then look
  untagged. A classifier that only reads the bytes reports VLAN 0 for everything.
  (Sabotage 1 proves the tests catch exactly that.)
  - The TCI is 16 bits: PCP (3), DEI (1), VID (12). Mask with `0x0fff`.
  - 802.1ad (QinQ, `0x88a8`) stacks tags; the outer one is "the VLAN".
  - An EtherType below `0x0600` is not a type but an 802.3 length (LLC frames).
- **Direction.** `sll_pkttype == PACKET_OUTGOING` means the host end sent it, so it
  went *to* the node. Everything else the host end received came *from* the node.
  The UI shows the node's point of view.
- **Drops.** When every block is still ours, the kernel drops and counts it. Read
  the count with `getsockopt(PACKET_STATISTICS)`, which *resets* it, so add it up.
- **Interface lifecycle.**
  - Link down sets `ENETDOWN` on the socket (`POLLERR`). Clear it with
    `SO_ERROR`; capture resumes on up.
  - A deleted interface doesn't reliably wake the socket at all. So on every idle
    wakeup (at least once a second) the worker checks `if_indextoname(ifindex)`,
    and stops with "interface … is gone".
  - `capture_start` replaces a stopped worker (port deleted and created again).
- **Counters vs rates.** netd keeps cumulative counters, which are cheap and never
  lose information. The API computes rates from two samples and its own monotonic
  clock. A counter going down means the worker restarted, so that interval gets no
  rate instead of a negative one.
- **Event volume.** Events are persisted, and the log keeps the newest 100 000.
  Publishing every port every second would push everything else out of the replay
  window. A port is republished only when its counters, its running state, or
  whether its rate is non-zero change. That last condition makes "now 0 pps" go
  out once when traffic stops; otherwise a UI would show the last rate forever.

## Problems hit
- **A test-helper trap: `node.exec("a && b")`.** It runs only `a` in the node. The
  shell splits the line at `&&` before `nsenter` runs, so `b` ran on the host. The
  node's VLAN interface stayed down, and the VLAN ping failed with "Network is
  unreachable". Found by printing the counters (VLAN 100 had only IPv6 chatter)
  and then the ping output. Fixed by one command per `exec`.
- **Symmetric traffic hides swapped directions.** Ping sends as many requests as
  replies, so a swap of `from_node`/`to_node` passed every test. A one-way test
  fixes that: ARP requests for an address nobody owns. To make it exact, the test
  interfaces use `addrgenmode none` (no IPv6 link-local address, so no
  neighbour-discovery/MLD chatter). That is a per-link setting inside the test's
  own namespace; no sysctl is touched.
- **`TPACKET_ALIGN` trips `-Wsign-conversion`.** The kernel macro uses a signed
  `~`. Replaced with a `constexpr` offset.
- **Each port has its own ring.** The gate first waited only for c's counters, then
  checked d's. d's block can be handed over up to 100 ms later, which made the gate
  flaky. Now it waits for every port it checks (5/5 runs).
- **netd binary out of date.** The scenario first ran a netd built before the
  handler change, so `hello` had no `net_raw`. Rebuild before running the Python
  scenario.

## Sabotage checks (each made a test fail, then reverted)
1. Ignore `TP_STATUS_VLAN_VALID`: the VLAN counts test fails.
2. Swap the direction test: only the new one-way ARP test fails.
3. Never notice a deleted interface: the "gone" test fails.
4. Don't skip tags in the bytes: the classifier unit tests fail.
5. Don't publish the drop to zero: the poller test fails.

## Debugging
- `ranlab-netd` logs `net_raw=yes|no` at startup. With no: `sudo setcap
  cap_net_admin,cap_sys_admin,cap_sys_ptrace,cap_net_raw+ep …/ranlab-netd`.
- Ask netd directly: `capture_stats` (see `proto/netd.md`). A port with
  `running: false` has its reason in `error`.
- Counters at 0 while a node pings: is the host end up (`ip -d link show rl…`)?
  Does `tcpdump -i rl… -e` see frames? Remember that capture is per *host end*.
- Everything shows VLAN 0 on a trunk: the tag is in metadata. Check the
  `TP_STATUS_VLAN_VALID` path. (`ethtool -k rl… | grep vlan` shows the offloads.)
- `drops` growing: the ring is too small for the rate, or the worker is starved.
  The ring is 8 MiB per port (`RingOptions`).
- `GET /api/v1/labs/{lab}/ports` is empty: the poller fetches once a second after
  startup. If netd is down, the API logs "port stats: …" once, and "answers again"
  when it recovers.

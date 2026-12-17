# Phase 27: Traffic and Packages views, and the demo lab (README Phase 4 gate)

## What was built
- **`#/packages`.**
  - The imported packages (ref, kind, when, digest), and a manifest summary for
    the selected one: command, capabilities, SDK, stages, consumes, interfaces,
    APIs.
  - **Upload** an `.rlpkg` from the page.
  - A refused package shows **every validation problem** the API listed.
- **`#/labs/<lab>/traffic`.**
  - Every port's counters (packets, bytes, drops, rate, per-VLAN split), updated
    live from `port.stats`.
  - Pick a port to get its newest frames, refreshed every 2 s.
  - A **tshark display filter** (`ptp`, `ecpri || ptp`) decodes on demand, and the
    ring downloads as **pcapng**.
- **The demo lab is `examples/labs/fh-smoke.json`,** with two new packages:
  - **`ptp-gm@1.0.0`:** a simulated grandmaster. Once a second it emits a
    `ptp.announce` event with its `clockClass`. It has a `clock` inspector and a
    `set_clock_class` action.
  - **`dummy-odu@0.3.0`:** an O-DU that waits in `ptp-locked` until a routed
    announce with clockClass 6 or 7 arrives, then runs `carrier-setup` →
    `cplane-active`.
    - If the GM degrades or goes quiet, `ptp-locked` fails with a warning; it
      locks again when the clock comes back.
    - It has a `sync` inspector (kv) and an `alarms` inspector (table: the O-RU's
      warnings, routed in).
  - A new stream route, `gm-announce-to-du` (`node.event`), wires them together.
    `node.event` is now an allowed route topic: nodes can message each other
    through the bus.
- **API: tshark decodes are rate-limited.** At most 2 run at once; past that the
  API answers **429 with `Retry-After: 1` at once**. Errors can now carry headers.
- **`RANLAB_INIT_BINARY=off`.** No init wrapper, for fabrics that only pretend.
- **`fake-netd.py`:** `capture_window` hands out (via SCM_RIGHTS, like netd)
  synthetic pcapng rings that fit each port. The fronthaul trunk carries eCPRI on
  VLAN 100 and PTP on 300; access ports carry PTP or ICMP. Its counters split the
  same way.
- **Gates:**
  - `test_demo_docker.py` (real containers, in-process API pieces): the O-DU locks
    only through the route, loses lock when the GM degrades, locks again, and
    receives the O-RU's alarms.
  - **The README Phase 4 gate in the UI** (`make web-gate`), with every step on
    the pages:
    1. Upload ptp-gm on the Packages page.
    2. See the three nodes on the topology.
    3. The O-DU page shows `ptp-locked`/`cplane-active` ok and the grandmaster's
       id.
    4. Run `set_clock_class 248` on the GM page; the O-DU page shows `ptp-locked`
       failed and "PTP lock lost".
    5. Recover.
    6. The Traffic page shows the trunk's VLAN 100/300 split, its eCPRI and PTP
       frames, and a `ptp` filter decoded by tshark as `eth › vlan › ptp`.

## Concepts
- **Timing before traffic.** In a real fronthaul the O-DU must not transmit until
  it is locked to a trustworthy clock. PTP Announce messages carry `clockClass`
  (6 = locked to GNSS, 7 = holdover within spec, 248 = free-running). The demo
  models exactly that decision; the grandmaster is simulated over ranlab events
  rather than real PTP frames.
- **Nodes talking through the bus.** `node.event` + a stream route = node-to-node
  messaging with the controller in the middle. Every message is persisted,
  ordered, rate-limited (`maxRatePerSec`), visible in the UI, and replayed after
  a reconnect (Phase 21b). The lab file declares who may talk to whom; the
  consumer's `consumes` declares what it accepts.
- **Raw uploads.** The package goes as the request body (`application/zip`), no
  multipart. openapi-fetch would JSON-encode a body by default, so the page
  passes a `bodySerializer` that returns the `File` unchanged (sabotage 1).
- **Rate limiting by concurrency.** The expensive thing is a tshark *process*, so
  the limit counts running decodes (a non-blocking semaphore), not requests per
  second.
  - **Refuse, don't queue.** A queue would hold HTTP connections and pile up
    behind a busy UI. 429 + `Retry-After` lets the client decide.
  - The test checks the refusal is *immediate*. A version that waited 3 s and
    then refused passed the first version of the test (sabotage 6).
- **Decode on demand, list on a timer.** The packet list is cheap (our own
  pcapng reader) and polls every 2 s. Decoding is expensive (tshark) and runs
  only on "Decode".
- **tshark's layer order.** `-T ek` JSON doesn't keep layers in protocol order
  (`vlan, ptp, frame, eth`). The real stack is the `frame.protocols` field
  (`eth:ethertype:vlan:ethertype:ptp`).

## Problems hit
- **`exec: "/usr/bin/gm-sim": permission denied`.** The new scripts weren't
  executable. The package zip keeps file modes, and Docker `COPY` keeps them
  too. Only a real container start showed it: `chmod +x`, committed with the
  exec bit.
- **The route enum didn't include `node.event`,** in the JSON Schema and the
  pydantic `Topic`, although the hub publishes it. Both were updated, and the
  README topics line too.
- **ranlab-init would wait forever for imaginary interfaces.** On a dry fabric,
  init's interface wait gives up (exit 124). Fixed with `RANLAB_INIT_BINARY=off`
  for the gate.
- **The fake's counters disagreed with its frames** (all traffic on the first
  VLAN, while a third of the frames were PTP on 300). Now both come from the same
  proportions.
- **Two assertions of mine were wrong:**
  - a regex anchored with `^300:` against the text "100: … · 300: …";
  - a layer list read from JSON key order.

  The live gate caught both.
- **`json.dumps` reformatted the hand-written lab file.** It was restored from
  git and edited as text: keep diffs minimal in files people read.
- **The fake WebSocket wasn't open yet** when the test sent an event: React runs
  effects just *after* the DOM commit (later still under fake timers). The test
  now waits for the socket instead of assuming it.

## Sabotage checks (each made a test fail, then reverted)
1. Upload without the raw `bodySerializer` (JSON-encoded): the upload test fails.
2. Validation problems not listed: the refused-upload test fails.
3. Protocol stack from JSON key order: the traffic test fails.
4. An O-DU that trusts any clockClass: `test_demo_docker` times out at "du1 to
   lose lock".
5. Decode slots never released: the slot test fails on the final request.
6. A queue (wait up to 3 s) instead of an immediate 429: caught by the "< 1 s"
   assertion. (It survived the first version of the test.)

## Debugging
- **The O-DU stays in `ptp-locked` (running).** Is the route there
  (`GET /api/v1/labs/<lab>/streams`, `gm-announce-to-du` with counts)? Is the GM
  announcing (its `announces_sent` metric)? The O-DU's `sync` inspector shows the
  last clockClass and the announce age.
- **An upload is refused.** The page lists the API's `problems`; the same checks
  run in `ranlab pkg build DIR` locally.
- **"N decodes are already running" (429).** Wait a second. If it persists, a
  tshark run is stuck: each has a timeout and is killed with its process group
  (Phase 23b).
- **No frames on a port.** With the real netd, check `capture_stats` running and
  the pcap ring (`.../pcap`). With fake-netd, frames exist only for captured
  ports of deployed labs.
- **Run the demo yourself, without root:** see `web/README.md` ("Trying it
  without root"). Use `--dry-fabric`, `RANLAB_INIT_BINARY=off`, import the four
  packages, then POST and deploy `examples/labs/fh-smoke.json`.

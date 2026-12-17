# Phase 28: Runtime link changes (VLAN move, up/down, netem)

## What was built
- **`PATCH /api/v1/labs/{lab}/links/{link}`.** It changes one link of a lab, in
  place. `link` is `node:iface`, as in the topology. The body holds only what
  changes:

  ```json
  {"vlan": 100}
  {"state": "down"}
  {"mode": "trunk", "vlans": [100, 200]}
  {"impairment": {"delayUs": 500, "jitterUs": 50, "lossPct": 1, "rateMbit": 100}}
  {"impairment": null}
  ```

  - The stored lab is changed first, and goes through **the same schema and
    semantic checks as a new lab file**. A PATCH can't store what a POST would
    refuse: it can't name an unknown switch, or make a trunk with no VLANs.
  - If the lab is deployed, the port follows at once, through two idempotent
    netd requests: `ensure_port` and `ensure_impairment`. Nothing else in the lab
    is touched. The node isn't restarted, and its interface stays the same one.
  - The result says `applied` (whether the lab was deployed) and `changed`
    (whether the port actually differed). It publishes a **`link.changed`**
    event.
  - Topology links now carry their `impairment`.
- **netd: `ensure_impairment`.** This is **tc netem** on the host end of a node
  port, spoken directly over rtnetlink in `netd/src/netfab/netem.cpp`; it never
  runs `tc`. It covers delay, jitter, loss and rate.
  - It reads the qdisc back first, so a repeat request reports `changed: false`.
  - All zero removes the impairment.
  - The protocol is in `proto/netd.md` and `proto/netd.schema.json`.
- **Reconcile applies `lab.impairments` on deploy.** It asks every port, so an
  impairment deleted from the lab file is also removed from the port on the next
  deploy.
- **Web: a link editor on the lab page.** Each port row gets an *Edit* button,
  which opens a form with switch, mode, VLAN(s), state and the four netem
  fields. Impairments show in the ports table and on the topology edges
  (`+50 µs ±5 µs · 1% loss`).
  - `useLab` refetches on `link.changed`, so a change made in one tab shows in
    every other open tab.
- **`scripts/fake-netd.py`** accepts impairments. A down port stops counting
  packets, and loss thins the synthetic traffic, so the UI gate can see a change
  take effect.

## Concepts

### Queueing disciplines, and where netem sits
Every interface has a **qdisc** (queueing discipline). It is the kernel's
outgoing packet scheduler for that interface:
- `ip link` shows it (`qdisc noqueue`, `qdisc fq_codel`…), and
  `tc qdisc show` lists them.
- **netem** ("network emulator") is a qdisc that holds packets back (delay,
  jitter), drops some (loss), or paces them (rate).

A qdisc only acts on **egress**, the packets the interface *sends*. The host end
of a veth sends towards the node, so an impairment on `rl…` (the host end)
affects **traffic going to the node**. Traffic the node sends is untouched. That
is why the editor says "towards the node", and why the ping test still sees the
full delay in the round trip.

```
node a ─ eth1 ═ rl-a ─┐            ┌─ rl-b [netem: +30 ms] ═ eth1 ─ node b
                      └─ bridge ───┘
   a→b: delayed (rl-b sends it to b)   b→a: not delayed
```

To impair both directions, impair both ends' ports. A lab file does this with one
`impairments` entry per port.

### tc over netlink, without `tc`
`tc qdisc replace dev X root netem delay 5ms` is a userspace program that sends
one netlink message. netd sends the same message itself.

**Setting a netem qdisc** is one message:

```
RTM_NEWQDISC  NLM_F_CREATE|NLM_F_REPLACE
  tcmsg { ifindex = X, parent = TC_H_ROOT, handle = 0 }
  TCA_KIND    "netem"
  TCA_OPTIONS
      struct tc_netem_qopt { limit = 1000, loss = …, … }   ← a plain C struct first
      TCA_NETEM_LATENCY64  (ns)                             ← then nested attributes
      TCA_NETEM_JITTER64   (ns)
      TCA_NETEM_RATE       { rate = bytes/s }   (+ TCA_NETEM_RATE64 above 4 GB/s)
```

- `CREATE|REPLACE` means "create, or replace whatever root qdisc is there".
  That is idempotent.
- `RTM_DELQDISC` removes it; the kernel's default qdisc comes back.
  "Nothing to delete" (`ENOENT`/`EINVAL`) counts as success.
- **Reading it back** is an `RTM_GETQDISC` dump. It is filtered to our ifindex
  and `parent == TC_H_ROOT` with kind `netem`, and the same layout is parsed
  back.

**netem's options are unusual.** Most qdiscs put only nested attributes in
`TCA_OPTIONS`. netem starts with a fixed `struct tc_netem_qopt` and puts the
attributes *after* it. This is the "compat" layout, kept from before netlink
attributes existed. If you parse it as attributes from byte 0, you read garbage.

**Units:**
- Latency and jitter are nanoseconds in the 64-bit attributes; the old 32-bit
  fields were in "ticks".
- Loss is a fraction of `UINT32_MAX`, so 1% = `0.01 × 4294967295` ≈ 42949673.
- Rate is in **bytes** per second, so 100 Mbit/s = 12 500 000.

The unit test pins these numbers. The integration test cross-checks them against
an independent decoder, `tc -j qdisc show`.

### Replace is a *change*, and keeps what you leave out
The test caught this bug. A delay-only netem replaced a netem that had a rate,
and **the old rate survived**. When the qdisc already exists,
`NLM_F_REPLACE` turns into a *change* of that qdisc. netem's change handler
leaves any setting alone whose attribute is absent.

The fix: always send `TCA_NETEM_RATE`, with 0 meaning "no limit". The general
lesson for netlink: **"replace" rarely means "start from scratch"**. Send every
field you own, or delete first.

### Idempotent ops: read, compare, act
`ensure_impairment` reads the current netem, compares it with what was asked,
and changes it only if they differ. This is the same pattern as `ensure_port`
(Phase 12). It buys three things:
- **Retries are safe.** Sending a PATCH twice does the same as sending it once.
- **`changed` is truthful.** The UI can say "the port already matched".
- **Reconcile can ask about every port on every deploy.** That is how an
  impairment *removed* from the lab file gets removed from the kernel: the next
  deploy asks for "none" on that port.

### A PATCH is checked like a new file
The server applies the patch to the stored lab's JSON, then runs the whole
document through `parse()`: JSON Schema first, then the semantic checks.

The alternative would be a second set of hand-written rules just for PATCH:
"switch must exist", "a trunk needs vlans", "jitter needs delay"… These would
drift from the file rules sooner or later. One validator means one truth, and
the problems come back with the same JSON Pointers (`/links/2/switch`) the
Packages page already displays.

Order matters. The patch is validated, *then* applied to the fabric, and *then*
stored:
- If netd refuses, nothing is stored, so the stored lab never describes a
  network that isn't there.
- If the change is invalid, netd is never asked.

### Changing a port in place
Moving a VLAN or taking a link down never deletes the veth:
- A VLAN move rewrites the bridge's per-port VLAN table: an `RTM_DELLINK`
  clears the old entries, then an `RTM_SETLINK` adds the new ones. Both are in
  the `AF_BRIDGE` family, with `IFLA_BRIDGE_VLAN_INFO` inside `IFLA_AF_SPEC`
  (Phase 9).
- Down/up flips `IFF_UP` on the host end. The node's own `eth1` stays up but
  loses carrier.
- netem is a qdisc swap.

The node keeps its interface (same ifindex), addresses, routes and open sockets.
Its capture keeps running too. From inside, it looks like what happens to a real
O-RU when someone re-patches its switch port. The gate test proves this by
comparing `eth1`'s ifindex before and after.

### Percent-encoding in paths
Link IDs contain `:` (`ru1:fh0`). openapi-fetch percent-encodes path parameters,
so the request goes out as `/links/ru1%3Afh0`, and Starlette decodes it back.

The unit test's fake fetch matches raw paths, so its route key had to be the
encoded form. The live gate proves the real server is fine with it.

## Problems hit
1. **`operator== = default` needs C++20.** netd is C++17. The fix was to write
   the comparison by hand (plus `!=`).
2. **Warnings as errors.** Three needed fixes:
   - `NLA_HDRLEN` is an `int` macro, so mixing it into size arithmetic tripped
     `-Wsign-conversion`. I used `sizeof(nlattr)` instead.
   - `NLMSG_DATA` is a C-style cast, which tripped `-Wold-style-cast`.
   - I switched to the project's way of parsing dumps: `memcpy` the headers out
     of the buffer, which also has no alignment promise.
3. **A replaced netem kept its old rate** (see "Replace is a change" above). The
   integration test's "delay only after full" step caught it, by comparing the
   bytes read back with what was sent.
4. **`json` `{}` is `null`, not `{}`.** In nlohmann::json, an empty brace list
   passed as `const json&` becomes `null`, and `update(null)` throws. The fix is
   to say `json::object()`.
5. **The shared `FakeNetd` didn't record requests**, and it said every existing
   port was unchanged. I made it keep each port's wiring and report `changed`
   honestly, as netd does. Otherwise "the same PATCH twice → `changed: false`"
   could not be tested.
6. **A lab with packages can't be reconciled in a unit test without a package
   store.** The reconcile test uses an image-only lab with an added impairment.
   fh-smoke is used only for the pure `impairment_args`.
7. **openapi-typescript makes every field with a default required.** That is
   right for responses, but wrong for the PATCH body, where the server fills
   them in. There is one documented cast in `linkPatch.ts`.
8. **The fake fetch route `…/links/c:eth1` never matched**, because the request
   path is `c%3Aeth1` (see percent-encoding above).

## Sabotage checks (each one broke a test, and was restored)
| Sabotage | Caught by |
|---|---|
| `ensure_impairment` skips the read-back and always sets | `EnsureImpairment.IdempotentExactAndRemovable` (`changed` on a repeat) |
| All-zero impairment doesn't clear the qdisc | `EnsureImpairment…` and `Runtime.PingBreaksAndRecovers…` (ping stays broken) |
| netem replace without the rate attribute (the real bug above) | `NetemTest.SetReadReplaceAndClear` |
| PATCH doesn't call `ensure_impairment` on a deployed lab | `test_deployed_lab_moves_the_port_live…` |
| PATCH validates with the model only, not `parse()` (schema + semantics) | `test_changes_are_checked_like_a_new_lab_file` |
| PATCH applies but doesn't store | `test_deployed_lab_moves_the_port_live…` (a redeploy would lose it) |
| Reconcile only asks ports that have an impairment | `test_impairments_are_applied_and_removed…` (a removed one would stay) |
| `useLab` ignores `link.changed` | `LabPage.test` "refetches when another tab changes a link" |
| `linkPatch` always sends `switch` | `linkPatch.test` "only what changed" |
| No "jitter needs delay" check in the form | `linkPatch.test` "refuses impossible impairments" |

## Gates
- **netd, root-free** (`unshare -rn`): `Runtime.PingBreaksAndRecoversWithoutRewiringTheNode`.
  Ping between two fake nodes breaks and recovers for each of: down/up, a VLAN
  move and back, and 100% loss and its removal. Each step uses the requests
  PATCH sends, and b's `eth1` ifindex never changes. It passed 4 runs in a row.
- **`NetemTest.DelayShowsUpInTheRoundTrip`:** with +30 ms on the port, the RTT is
  ≥ 30 ms; cleared, it is < 15 ms.
- **UI, live** (`make web-gate`, real API + dry fake netd): edit the demo's
  `ru1:fh0` from the lab page.
  - Down, +2 ms and 1% loss: the row shows "down (by the lab)", netd reports the
    port down, and the rate drops to 0 pps.
  - Then back to up with 50 µs ± 5 µs, and traffic resumes.
  - It passed 3 runs in a row with no leftovers.

## Debugging
- **See what netd did:**
  - `tc qdisc show dev rl…` (or `tc -j …`) for the impairment;
  - `bridge vlan show dev rl…` for VLANs;
  - `ip -d link show rl…` for state.
- **"I removed the impairment from the lab file and it's still there":** the
  removal happens on the next deploy (or a PATCH with `"impairment": null`).
  `tc qdisc show` shows whether netem is still the root.
- **Delay is only one way:** that is by design (egress, see above). Impair the
  other port too.
- **`422` on PATCH:** the `problems` list says what the *whole lab* would break,
  as JSON Pointers into the lab file.
- **`409 node … is not running`:** the lab says deployed, but the node's
  container is gone. Redeploy.
- **`changed: false` when you expected a change:** netd read back and the port
  already matched. Compare `tc -j` output with the units above. Loss is a
  fraction of 2³²−1, and rate is bytes/s, not bits.

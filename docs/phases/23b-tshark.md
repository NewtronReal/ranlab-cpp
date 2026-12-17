# Phase 23b: deep decode with tshark

## What was built
- `ranlab_controller/capture/tshark.py`: `decode(frames, display_filter)` runs
  `tshark -T ek` over a window of frames and returns each frame's layers, field by
  field. `FilterError`, `TsharkMissing` and `TsharkError` say what went wrong.
- `capture/pcapng.py` gained `write_packets()`. It rewrites the chosen frames
  (timestamps, directions and lengths kept) into a small pcapng for tshark's stdin.
- `GET /api/v1/labs/{lab}/nodes/{node}/ports/{iface}/decode`:
  - one frame (`index`, the same index as in `/packets`), or the newest `last`
    frames (≤ 200);
  - optional `filter`, a Wireshark display filter;
  - errors: 422 bad filter, 404 no such index, 503 no tshark, 502 tshark failed.
- **Gate (real netd, fabric scenario).** Node d sends eCPRI IQ-data frames and PTP
  Announces on VLAN 100 (`tests/send_fronthaul.py`, a raw `AF_PACKET` socket in d's
  namespace). They come out of netd's ring, and tshark decodes them:
  - eCPRI revision 1;
  - VLAN 100 (the tag put back by Phase 23);
  - PTP message type 11 (Announce), with sequence ids 100, 101, 102 in order.
- CI installs tshark, so these tests run there too.

## Concepts
- **Two tiers of decoding.** The light decoder (Phase 23) is ours: fast, one line,
  for lists of thousands of frames. tshark is the deep tier: thousands of
  dissectors (Wireshark 4.6 even decodes O-RAN fronthaul U-plane inside eCPRI), but
  a subprocess per request. So it runs on demand, over a small window.
- **`-T ek`.** Newline-delimited JSON in Elasticsearch's bulk format: an
  `{"index": …}` line, then `{"timestamp", "layers"}`. Field names are
  `<protocol>_<field.path>` with dots as underscores, e.g. `ecpri_ecpri_revision`,
  `ptp_ptp_v2_sequenceid`, `vlan_vlan_id`. Values are strings. Malformed frames
  show up as a `_ws_malformed` layer: the first PTP test frame had
  `messageLength = 0`, and tshark said so.
- **Running a tool on untrusted input safely.**
  - *No shell*: an argument list.
  - *The filter is one argument*. It is never pasted into an expression of ours. To
    choose the frames, we hand tshark a file with only those frames, instead of
    writing `frame.number >= N && (user filter)`. With pasting, `1) || (1` would
    escape the window. Sabotage 3 pastes it, and two tests fail.
  - *`-n`*: no name resolution, so decoding never sends DNS queries.
  - *A clean environment*: an explicit `env`. The API's environment (tokens,
    proxies) is not inherited. `WIRESHARK_CONFIG_DIR` and `HOME` point at a fresh
    temporary directory, so no personal preferences or Lua plugins load.
  - *Bounded*: a timeout, then `killpg`. The process starts in its own session
    (`start_new_session`), so the kill gets anything tshark started too. Output is
    capped.
- **Exit codes carry meaning.** tshark exits 4 for an invalid display filter. That
  is how a 422 is told apart from a crash (502), more reliably than matching the
  wording of a message.
- **Testing a subprocess boundary with a fake.** A tiny Python "tshark" (via
  `RANLAB_TSHARK`) reports its own argv, environment and cwd as an `ek` document,
  sleeps forever, or prints garbage. So the sandbox, the timeout and the error
  paths are tested exactly, while the real tshark tests the decoding.

## Problems hit
- **Wrong guess about tshark's error text.** I matched "filter" in the message.
  tshark says `"…" is not a valid protocol or protocol field` or `")" was
  unexpected in this context`. Switched to the documented exit status 4.
- **A vacuous assertion again** (`… == [10] or True`). It is replaced by two real
  checks, and I searched the whole repo for `or True` and similar always-true
  patterns: none left. A test that can't fail is worse than no test, because it
  looks like coverage.
- **A CI edit that didn't apply.** `ninja-build` is installed in two jobs, so my
  "must match exactly once" edit refused and wrote nothing. The edit now targets
  the C++ job by line, and I checked it with `git diff --stat`.

## Sabotage checks (each made a test fail, then reverted)
1. Inherit the API's environment: the sandbox test fails (the secret leaks).
2. Off-by-one frame index mapping: four tests fail.
3. Paste the user's filter into our own expression: the escape test and the
   argument test fail.

## Debugging
- **503 "tshark is not installed".** `dnf install wireshark-cli` (Fedora) or
  `apt install tshark`. `RANLAB_TSHARK` can point at a specific binary.
- **422 with a caret under part of your filter.** That is tshark's own message. Try
  the filter in Wireshark's filter bar; it is the same language.
- **Run the same command yourself:**
  `curl -o w.pcapng …/pcap`, then `tshark -n -r w.pcapng -T ek -Y 'ecpri || ptp' | head`.
- **A field you expect is missing.** The frame may be malformed. Look for
  `_ws_malformed` / `_ws_expert` in its layers. Also, `ek` uses the field's filter
  name with dots → underscores (`ptp.v2.sequenceid` → `ptp_ptp_v2_sequenceid`).
- **Slow decodes.** Each request is one tshark start (~0.2–0.5 s). Ask for a
  smaller `last`, or one `index`.

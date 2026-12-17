# Phase 23: pcapng rings, download, and a light decoder

## What was built
- **netd `capture/pcapng.*`.** A hand-written pcapng encoder: a Section Header
  Block, an Interface Description Block (Ethernet, nanosecond timestamps, the port
  name and alias), and an Enhanced Packet Block per frame with a direction flag.
  VLAN tags the kernel stripped are put back into the frame, priority bits
  included.
- **netd `capture/pcap_ring.*`.** A ring of segment files per port (4 × 4 MiB).
  Every segment starts its own section. The oldest is deleted when a new one
  starts. Leftovers from a crashed netd are cleared, and `O_EXCL` means netd never
  writes into a file it didn't create.
- **netd `capture_window`.** Returns the ring as **file descriptors** passed over
  the Unix socket (`SCM_RIGHTS`), plus the number of complete bytes in each.
  `--capture-dir` (default `capture/` next to the socket, 0700).
- **API.**
  - `GET /api/v1/labs/{lab}/nodes/{node}/ports/{iface}/pcap` streams the ring as
    one `.pcapng`.
  - `…/packets?limit=N` lists the newest frames with one-line summaries.
  - `ranlab_controller.capture` has a pcapng reader (both byte orders, every
    length checked) and light decoders: Ethernet, 802.1Q/802.1ad, ARP, IPv4/IPv6,
    ICMP, UDP/TCP, the eCPRI common header, and the PTP message type (on Ethernet or
    UDP 319/320).
- **Gate (real netd, fabric scenario).** d's trunk ring holds the VLAN 200 pings
  with their tags. Our reader decodes them, and **tshark reads the file** and finds
  them with `vlan.id == 200 && icmp`. `down` leaves no ring behind. Together with
  Phase 22's `port.stats` (pps) on the event stream, this is the README's Phase 3
  gate.

## Concepts
- **pcapng blocks.** `type | length | body | length`, padded to 4 bytes. Readers
  skip types they don't know, which is how the format stays extensible. The length
  at both ends lets a reader check its place (and walk backwards).
- **Byte order.** pcapng is written in the *writer's* byte order. The SHB magic
  `0x1A2B3C4D` tells the reader which. The SHB type `0A 0D 0D 0A` is a byte
  palindrome on purpose: it can be recognised before the byte order is known.
  (Our reader at first read *every* block type little-endian, so big-endian files
  silently lost all their packets. The byte-order test caught it.)
- **Sections concatenate.** Each segment is a complete file starting with an SHB,
  so the download is just the segments one after another. Wireshark reads several
  sections in one file.
- **Timestamps.** `if_tsresol = 9` means nanoseconds (TPACKET_V3 gives
  `tp_sec`/`tp_nsec`). Without the option, readers assume microseconds.
- **Putting the tag back.** The IDB says "Ethernet", so a frame in the file should
  look as it did on the wire. The tag goes after the two MAC addresses, big-endian
  on the wire whatever the host order, with the TPID from
  `TP_STATUS_VLAN_TPID_VALID` (0x88a8 for QinQ). On tagged frames tshark shows
  `eth.type == 0x8100` and the real type in `vlan.etype`.
- **Passing file descriptors (SCM_RIGHTS).** A Unix socket can carry open
  descriptors as ancillary data. The kernel installs *new* descriptors in the
  receiver that refer to the same open files. So the API reads rings it has no
  permission to open by name (0700/0600, maybe root-owned), and netd never has to
  make captured traffic world-readable.
  - Receive with `recvmsg` and a control buffer. `recv` silently drops the
    descriptors; sabotage 3 shows exactly that.
  - Add `MSG_CMSG_CLOEXEC` so a child process (docker, tshark) can't inherit them.
  - Close what you get, even on errors. The fake netd records the inodes of
    everything it hands out, and the test checks they were closed. It compares the
    inode because a closed fd *number* is quickly reused.
- **unlink vs open files.** `unlink()` removes a *name*; the file lives until its
  last descriptor closes. A download holding a segment that rotation deletes still
  reads it whole. This is why readers get descriptors, not paths.
- **"Complete bytes".** The worker writes each ring block's records in one go and
  only then advances the segment's byte count, so a reader stops at a record
  boundary. The fake netd appends junk past that count, and the test proves the
  download ignores it.
- **Shallow decoders.** A packet list needs one line per frame, fast, and must
  never crash on a short or odd frame: every read is bounds-checked. Field-by-field
  decoding is tshark's job (Phase 23b).

## Problems hit
- **The byte-order bug in the reader** (above). It was found by building a
  big-endian section by hand in the test.
- **Deleting the directory under a new ring.** When a stopped worker was replaced,
  the new ring opened the port's directory first. Then the old ring's destructor
  removed "its" directory, and the new ring would fail on its first rotation. Now
  the old worker is destroyed first.
- **Order at startup.** The capture directory sits next to the socket, so it has
  to be created after `prepare_path` creates the socket's directory.
- **More timing flakes in the scenario.** The wait loop and the checks asked
  different questions (c's total vs c's IPv4 count). Now one predicate covers every
  check and the loop waits for it (6/6 runs). A general rule for asynchronous
  checks: wait for *exactly* the condition you assert.
- **The tshark test's first expectation was wrong.** tshark said `eth.type` 0x8100
  for the tagged frame, which is correct. The test now checks both `eth.type` and
  `vlan.etype`, which proves the tag is really in the bytes.

## Sabotage checks (each made a test fail, then reverted)
1. Don't put the tag back: the scenario's "ICMP on VLAN 200 in d's ring" fails.
2. Never delete the oldest segment: two ring tests fail.
3. Python client uses `recv` instead of `recvmsg`: the scenario fails (descriptor
   count mismatch).
4. Download ignores the complete-bytes count: the download test fails (junk at the
   end).

## Debugging
- **"Wireshark says the file is cut short."** Compare the size with `segments[].bytes`
  from `capture_window`. Run `capinfos file.pcapng` and `tshark -r file -V | head`.
- **No VLAN tags in the file on a trunk.** Check the `tag.present` path in
  `Worker::walk_block`, and whether `TP_STATUS_VLAN_VALID` is set
  (`ethtool -k rl… | grep vlan`).
- **`capture_window` → `ENODATA`.** netd was started without rings. In tests,
  `Context.capture_dir` is empty.
- **`ENOENT`.** The port isn't captured; deploy the lab. The API turns this into
  409 "is the lab deployed?".
- **Leaked descriptors in the API.** `ls -l /proc/<api pid>/fd` shows deleted
  `seg-*.pcapng` files that are still open.
- **Rings on disk.** `sudo ls -l <socket dir>/capture/` shows one directory per
  captured port; it is empty after `down`.

# Phase 7: rtnetlink in C++ (netd)

## What was built
- `netd/src/common/status.hpp`: `Status` and `Result<T>`, errors as values with an
  errno code, context and optional kernel text.
- `netd/src/netlink/message.*`: builds netlink messages byte by byte.
- `netd/src/netlink/socket.*`: an RAII `NETLINK_ROUTE` socket; `request()` sends one
  message and waits for its ACK, decoding errors and extended-ACK text.
- `netd/src/netfab/names.*`: hashed names (`rlbr-xxxxxxxx`, `rlxxxxxxxx`), aliases, and
  `is_managed_name()` (netd only touches `rl*`).
- `netd/src/netfab/link.*`: create/ensure bridge (VLAN filtering on), set up/down,
  set alias, delete (idempotent).
- Tests: 12 new unit tests and 6 integration tests that run against the real kernel
  inside `unshare --user --map-root-user --net` (no root).
- [ADR 0003](../adr/0003-fewer-dependencies.md): no libmnl, protobuf or libpcap.

## Concepts

**What netlink is.** The kernel's message-based API for networking. `ip link add ...`
is a program that builds a netlink message and sends it on an `AF_NETLINK` socket.
netd does the same thing directly.

**Message layout** (`ip link add rlbr-x type bridge vlan_filtering 1`):
```
nlmsghdr   len | type=RTM_NEWLINK | flags=REQUEST|ACK|CREATE|EXCL | seq | pid
ifinfomsg  family=AF_UNSPEC, index=0
rtattr     IFLA_IFNAME "rlbr-x\0"
rtattr     IFLA_LINKINFO (nested)
  rtattr     IFLA_INFO_KIND "bridge\0"
  rtattr     IFLA_INFO_DATA (nested)
    rtattr     IFLA_BR_VLAN_FILTERING u8 1
```
Every piece is padded to 4 bytes; `rta_len` counts the attribute without its padding;
a nested attribute's length covers all its children.

**ACKs and errors.** With `NLM_F_ACK`, the kernel answers with `NLMSG_ERROR`; `error == 0`
means success, otherwise it is `-errno`. With `NETLINK_EXT_ACK` the answer can carry a
text message (`NLMSGERR_ATTR_MSG`), and `NETLINK_CAP_ACK` stops the kernel echoing our
whole request back. Sequence numbers match answers to requests.

**Flags that encode intent:** `NLM_F_CREATE` (create if missing), `NLM_F_EXCL` (fail if
it exists). `ensure_bridge` turns `EEXIST` into success: **idempotency**, so the
reconciler can repeat any step after a crash.

**C++ techniques:**
- RAII socket: closed exactly once; movable, not copyable (`= delete`).
- `std::memcpy` to read and write structs in byte buffers, avoiding unaligned access and
  strict-aliasing undefined behaviour (which ASan/UBSan would flag).
- No kernel macros (`NLMSG_ALIGN`, `RTA_DATA`): they use C casts that `-Wold-style-cast`
  rejects; `align4()` and explicit offsets replace them.
- `Result<T>` built on `std::variant<T, Status>` (C++23 would use `std::expected`).

**Safety:** names are validated (`is_valid_ifname`) and netd refuses anything not
named `rl*`, so a bug or a bad request cannot delete `eth0`. The alias
`ranlab:<lab>/<node>/<iface>` records ownership; `ip link` shows it.

## Problems hit
- `-Werror=extra`: `up ? IFF_UP : 0U` mixes an enum and an integer; fixed with a cast.
- The first "kernel error text" test checked nothing (the kernel sends no text for
  `EEXIST`). Replaced with an unknown link type, which returns
  `Operation not supported (Unknown device type)`; that proves the ext-ACK parser works.

## Debugging
- Watch netd's netlink traffic: `strace -f -e trace=sendto,recvfrom -xx build/netd-dev/...`
- Watch all link changes live in another terminal: `ip monitor link`.
- Decode what a command sends: `strace -e trace=sendmsg -xx ip link add rlx type bridge`
  and compare with our bytes in `message_test.cpp`.
- Run one integration test: `unshare --user --map-root-user --net build/netd-dev/netd_integration_tests --gtest_filter='LinkTest.UpDownAndAlias'`.
- `EPERM` with "netd only manages interfaces named rl*": the name was refused on purpose.
- `EPERM` without that text: no `CAP_NET_ADMIN` (run inside `unshare`, or `setcap` the binary).

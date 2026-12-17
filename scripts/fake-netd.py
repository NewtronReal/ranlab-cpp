#!/usr/bin/env python3
"""A stand-in for ranlab-netd, for UI demos and the UI's live gates. No root needed.

It speaks the real netd protocol (proto/netd.md: 4-byte length + JSON) on a Unix
socket and keeps an imaginary fabric. It never touches the network.

- `--lab FILE` pretends that lab is already wired: `list` reports its switches
  and ports as present and up.
- `--dry-fabric` also *accepts* the operations that would change the host
  (ensure_*, delete_*, teardown, capture_start/stop) and records them, so a real
  `deploy` runs end to end: the containers start, while the veths and bridges
  exist only here. Without it those operations are refused with ENOSYS.

Every captured port's counters grow at a steady, made-up rate, and
`capture_window` hands out (like netd, as file descriptors) a pcapng ring of
synthetic frames that fit the port: eCPRI and PTP on fronthaul trunks, PTP or
ICMP on access ports. Real decoders (tshark) read them like any capture.

    scripts/fake-netd.py --socket /tmp/fake-netd.sock --lab examples/labs/two-node-vlan.json
    ranlab serve --netd-socket /tmp/fake-netd.sock
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import socketserver
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any

PORT_PPS = {"access": 50.0, "trunk": 200.0}  # pretend rates, by port mode
WINDOW = 48  # frames in each pretend ring
PTP_VLAN = 300  # the fronthaul labs put PTP on VLAN 300
PTP_MCAST = bytes.fromhex("011b19000000")


def mac(text: str) -> bytes:
    """A stable, locally administered unicast MAC per port."""
    return bytes([0x02]) + zlib.crc32(text.encode()).to_bytes(4, "big") + b"\x01"


def tag(vlan: int | None, ethertype: int) -> bytes:
    if vlan is None:
        return struct.pack("!H", ethertype)
    return struct.pack("!HHH", 0x8100, vlan, ethertype)


def ecpri(seq: int) -> bytes:
    # eCPRI rev 1, IQ data: PC_ID 0x0102, SEQ_ID seq, then 8 bytes of "IQ".
    return bytes([0x10, 0x00]) + struct.pack("!HHBB", 12, 0x0102, seq & 0xFF, 0x80) + b"\x11" * 8


def ptp(seq: int) -> bytes:
    msg = bytearray(64)  # Announce (0x0B) or Sync (0x00), PTP v2, domain 24
    msg[0], msg[1], msg[4] = (0x0B if seq % 4 == 0 else 0x00), 0x02, 24
    msg[2:4] = struct.pack("!H", 64 if seq % 4 == 0 else 44)
    msg[30:32] = struct.pack("!H", seq & 0xFFFF)
    return bytes(msg[: 64 if seq % 4 == 0 else 44])


def icmp_echo(seq: int, src: bytes, dst: bytes) -> bytes:
    ip_src, ip_dst = b"\x0a\x00\x00" + src[-2:-1], b"\x0a\x00\x00" + dst[-2:-1]
    payload = struct.pack("!BBHHH", 8, 0, 0, 0x1234, seq & 0xFFFF) + b"ranlab" * 6
    total = 20 + len(payload)
    hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, seq, 0, 64, 1, 0, ip_src, ip_dst)
    return hdr + payload


def count(n: int) -> dict[str, int]:
    return {"packets": n, "bytes": n * 128}


def split(link: dict[str, Any], n: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Counters by VLAN ("0" = untagged) and ethertype, in the same proportions as
    the frames below: on a trunk with VLAN 300, a third is PTP there."""
    vlans = [v for v in link["vlans"] if v is not None]
    if link["mode"] == "trunk":
        ptp = n // 3 if PTP_VLAN in vlans else 0
        by_vlan = {str(vlans[0]): count(n - ptp), **({str(PTP_VLAN): count(ptp)} if ptp else {})}
        by_type = {"0xaefe": count(n - ptp), **({"0x88f7": count(ptp)} if ptp else {})}
        return by_vlan, by_type
    ethertype = "0x88f7" if vlans and vlans[0] == PTP_VLAN else "0x0800"
    return {"0": count(n)}, {ethertype: count(n)}


def frames(link: dict[str, Any], alias: str, now_ns: int) -> list[Any]:
    """WINDOW frames, 1 ms apart, ending now; what this kind of port would carry."""
    from ranlab_controller.capture.pcapng import Packet  # the controller's tested writer

    src, peer = mac(alias), mac(alias + "/peer")
    vlans = [v for v in link["vlans"] if v is not None]
    out = []
    for i in range(WINDOW):
        ts = now_ns - (WINDOW - i) * 1_000_000
        incoming = i % 2 == 1
        a, b = (peer, src) if incoming else (src, peer)
        if link["mode"] == "trunk":
            if PTP_VLAN in vlans and i % 3 == 0:
                data = PTP_MCAST + a + tag(PTP_VLAN, 0x88F7) + ptp(i)
            else:
                data = b + a + tag(vlans[0], 0xAEFE) + ecpri(i).ljust(42, b"\0")
        elif vlans and vlans[0] == PTP_VLAN:  # access: tags were removed by the bridge
            data = PTP_MCAST + a + tag(None, 0x88F7) + ptp(i)
        else:
            data = b + a + tag(None, 0x0800) + icmp_echo(i // 2, a, b)
        out.append(Packet(ts, "", "in" if incoming else "out", data, len(data)))
    return out


def name(prefix: str, text: str) -> str:
    return f"{prefix}{zlib.crc32(text.encode()):08x}"


class Fabric:
    """Links by alias, like the kernel would hold them; captured ports by alias."""

    def __init__(self, dry: bool) -> None:
        self.dry = dry
        self.lock = threading.Lock()
        self.links: dict[str, dict[str, Any]] = {}
        self.ports: dict[str, dict[str, Any]] = {}
        self.impairments: dict[str, dict[str, Any]] = {}  # alias -> netem settings

    def wire(self, lab: dict[str, Any]) -> None:
        for sw in lab.get("switches", []):
            self.ensure_switch(lab["name"], sw["name"])
        for li in lab.get("links", []):
            self.ensure_port(lab=lab["name"], **li)
            self.capture_start(lab["name"], li["node"], li["iface"])

    def ensure_switch(self, lab: str, switch: str) -> dict[str, Any]:
        alias = f"ranlab:{lab}/{switch}"
        changed = alias not in self.links
        link = {"name": name("rlbr-", alias), "alias": alias, "kind": "bridge",
                "master": "", "up": True, "mtu": 1500}  # fmt: skip
        self.links.setdefault(alias, link)
        return {"name": link["name"], "changed": changed}

    def ensure_port(self, **a: Any) -> dict[str, Any]:
        alias = f"ranlab:{a['lab']}/{a['node']}/{a['iface']}"
        link = {"name": name("rl", alias), "alias": alias, "kind": "veth",
                "master": name("rlbr-", f"ranlab:{a['lab']}/{a['switch']}"),
                "up": a.get("state", "up") == "up", "mtu": a.get("mtu", 1500),
                "mode": a["mode"], "vlans": a.get("vlans") or [a.get("vlan")]}  # fmt: skip
        changed = self.links.get(alias) != link
        self.fold(alias)  # counters so far at the old rate, from now at the new one
        self.links[alias] = link
        return {"name": link["name"], "changed": changed}

    def ensure_impairment(self, **a: Any) -> dict[str, Any]:
        alias = f"ranlab:{a['lab']}/{a['node']}/{a['iface']}"
        if alias not in self.links:
            raise KeyError(f"no port {alias}")
        settings = {k: v for k, v in a.items() if k not in ("lab", "node", "iface") and v}
        changed = self.impairments.get(alias, {}) != settings
        self.fold(alias)
        if settings:
            self.impairments[alias] = settings
        else:
            self.impairments.pop(alias, None)
        return {"name": self.links[alias]["name"], "changed": changed}

    def pps(self, alias: str) -> float:
        """Synthetic packets/s: none while down, fewer with loss."""
        link = self.links[alias]
        if not link["up"]:
            return 0.0
        loss = self.impairments.get(alias, {}).get("loss_pct", 0)
        return PORT_PPS[link["mode"]] * (1 - loss / 100)

    def fold(self, alias: str) -> None:
        """Bank the packets counted so far, before the rate changes."""
        p = self.ports.get(alias)
        if p is not None and alias in self.links:
            now = time.monotonic()
            p["base"] += (now - p["started"]) * self.pps(alias)
            p["started"] = now

    def capture_start(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        alias = f"ranlab:{lab}/{node}/{iface}"
        if alias not in self.links:
            raise KeyError(f"no port {alias}")
        self.ports[alias] = {"lab": lab, "node": node, "iface": iface,
                             "started": time.monotonic(), "base": 0.0}  # fmt: skip
        return {"name": self.links[alias]["name"], "changed": True}

    def capture_window(self, lab: str, node: str, iface: str) -> tuple[dict[str, Any], list[int]]:
        from ranlab_controller.capture.pcapng import write_packets

        alias = f"ranlab:{lab}/{node}/{iface}"
        if alias not in self.ports:
            raise KeyError(f"port {alias} is not captured")
        link = self.links[alias]
        data = write_packets(frames(link, alias, time.time_ns()), interface=link["name"])
        fd = os.memfd_create("fake-netd-ring", os.MFD_CLOEXEC)
        os.write(fd, data)
        return {"name": link["name"], "segments": [{"bytes": len(data)}]}, [fd]

    def capture_stop(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        return {"changed": self.ports.pop(f"ranlab:{lab}/{node}/{iface}", None) is not None}

    def delete(self, alias: str) -> dict[str, Any]:
        self.ports.pop(alias, None)
        self.impairments.pop(alias, None)
        return {"changed": self.links.pop(alias, None) is not None}

    def teardown(self, lab: str) -> dict[str, Any]:
        gone = [a for a in self.links if a.startswith(f"ranlab:{lab}/")]
        for a in gone:
            self.ports.pop(a, None)
            self.impairments.pop(a, None)
        return {"deleted": [self.links.pop(a)["name"] for a in gone]}

    def stats(self, lab: str | None) -> list[dict[str, Any]]:
        out = []
        for alias, p in self.ports.items():
            if lab and p["lab"] != lab:
                continue
            link = self.links[alias]
            n = int(p["base"] + (time.monotonic() - p["started"]) * self.pps(alias))
            vlans, ethertypes = split(link, n)
            out.append({"lab": p["lab"], "node": p["node"], "iface": p["iface"],
                        "name": link["name"], "running": True, "error": "", "drops": 0,
                        **count(n), "from_node": count(n // 2), "to_node": count(n - n // 2),
                        "pcap": None, "vlans": vlans, "ethertypes": ethertypes})  # fmt: skip
        return out


CHANGES = {"ensure_switch", "ensure_port", "ensure_impairment", "delete_switch",
           "delete_port", "teardown", "capture_start", "capture_stop"}  # fmt: skip


def handle(fabric: Fabric, req: dict[str, Any]) -> dict[str, Any]:
    op, a = req.get("op"), req.get("args") or {}
    if op in CHANGES and not fabric.dry:
        raise LookupError(f"{op} (start it with --dry-fabric to accept changes)")
    with fabric.lock:
        if op == "hello":
            caps = {c: True for c in ("net_admin", "sys_admin", "sys_ptrace", "net_raw")}
            return {"protocol": 1, "version": "fake", "capabilities": caps}
        if op == "list":
            prefix = f"ranlab:{a['lab']}/" if a.get("lab") else "ranlab:"
            fields = ("name", "alias", "kind", "master", "up", "mtu")
            links = [li for al, li in fabric.links.items() if al.startswith(prefix)]
            return {"links": [{k: li[k] for k in fields} for li in links]}
        if op == "capture_stats":
            return {"ports": fabric.stats(a.get("lab"))}
        if op == "ensure_switch":
            return fabric.ensure_switch(a["lab"], a["switch"])
        if op == "ensure_port":
            return fabric.ensure_port(**a)
        if op == "ensure_impairment":
            return fabric.ensure_impairment(**a)
        if op == "delete_switch":
            return fabric.delete(f"ranlab:{a['lab']}/{a['switch']}")
        if op == "delete_port":
            return fabric.delete(f"ranlab:{a['lab']}/{a['node']}/{a['iface']}")
        if op == "teardown":
            return fabric.teardown(a["lab"])
        if op == "capture_start":
            return fabric.capture_start(a["lab"], a["node"], a["iface"])
        if op == "capture_stop":
            return fabric.capture_stop(a["lab"], a["node"], a["iface"])
    raise LookupError(op)


def handle_with_fds(fabric: Fabric, req: dict[str, Any]) -> tuple[dict[str, Any], list[int]]:
    """Like handle(), for the one op whose answer carries descriptors."""
    if req.get("op") == "capture_window":
        a = req.get("args") or {}
        with fabric.lock:
            return fabric.capture_window(a["lab"], a["node"], a["iface"])
    return handle(fabric, req), []


def serve(sock: str, fabric: Fabric) -> None:
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            while header := self.rfile.read(4):
                (n,) = struct.unpack(">I", header)
                req = json.loads(self.rfile.read(n))
                fds: list[int] = []
                try:
                    result, fds = handle_with_fds(fabric, req)
                    resp = {"id": req.get("id"), "ok": True, "result": result}
                except LookupError as e:
                    err = {"code": "ENOSYS", "errno": 38, "message": f"fake netd does not do {e}"}
                    resp = {"id": req.get("id"), "ok": False, "error": err}
                except KeyError as e:
                    err = {"code": "ENOENT", "errno": 2, "message": str(e)}
                    resp = {"id": req.get("id"), "ok": False, "error": err}
                body = json.dumps(resp).encode()
                frame = struct.pack(">I", len(body)) + body
                if fds:  # SCM_RIGHTS on the frame's first byte, as netd does
                    try:
                        sent = socket.send_fds(self.request, [frame[:1]], fds)
                        self.wfile.write(frame[sent:])
                    finally:
                        for fd in fds:
                            os.close(fd)
                else:
                    self.wfile.write(frame)

    if os.path.exists(sock):
        os.unlink(sock)
    # SIGTERM normally ends Python without running `finally`; make it an exit
    # that does, so the socket file is removed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with socketserver.ThreadingUnixStreamServer(sock, Handler) as srv:
        srv.daemon_threads = True
        print(f"fake-netd: listening on {sock} (a stand-in: touches nothing)", file=sys.stderr)
        try:
            srv.serve_forever()
        finally:
            os.unlink(sock)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--socket", required=True)
    ap.add_argument("--lab", action="append", default=[], help="a lab file to pretend is wired")
    ap.add_argument("--dry-fabric", action="store_true", help="accept and record fabric changes")
    args = ap.parse_args()
    fabric = Fabric(args.dry_fabric)
    for p in args.lab:
        fabric.wire(json.loads(Path(p).read_text()))
    serve(args.socket, fabric)


if __name__ == "__main__":
    main()

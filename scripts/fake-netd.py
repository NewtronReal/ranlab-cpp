#!/usr/bin/env python3
"""A stand-in for ranlab-netd, for UI demos and the UI's live gate. No root needed.

It speaks the real netd protocol (proto/netd.md: 4-byte length + JSON) on a Unix
socket, and pretends every lab given with --lab is wired: `list` reports each
switch and port as present and up, and `capture_stats` returns counters that grow
at a steady rate. Everything that would change the host (ensure_*, delete_*,
teardown, capture_start) is refused with ENOSYS. It never touches the network.

    scripts/fake-netd.py --socket /tmp/fake-netd.sock --lab examples/labs/two-node-vlan.json
    ranlab serve --netd-socket /tmp/fake-netd.sock
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socketserver
import struct
import sys
import time
import zlib
from pathlib import Path
from typing import Any

PORT_PPS = {"access": 50.0, "trunk": 200.0}  # pretend rates, by port mode


def name(prefix: str, text: str) -> str:
    return f"{prefix}{zlib.crc32(text.encode()):08x}"


class Fabric:
    def __init__(self, labs: list[dict[str, Any]]) -> None:
        self.started = time.monotonic()
        self.links: list[dict[str, Any]] = []
        self.ports: list[dict[str, Any]] = []
        for lab in labs:
            for sw in lab.get("switches", []):
                alias = f"ranlab:{lab['name']}/{sw['name']}"
                self.links.append({"name": name("rlbr-", alias), "alias": alias, "kind": "bridge",
                                   "master": "", "up": True, "mtu": 1500})  # fmt: skip
            for li in lab.get("links", []):
                node, iface = li["node"], li["iface"]
                alias = f"ranlab:{lab['name']}/{node}/{iface}"
                bridge = name("rlbr-", f"ranlab:{lab['name']}/{li['switch']}")
                port = {"name": name("rl", alias), "alias": alias, "kind": "veth", "master": bridge,
                        "up": True, "mtu": li.get("mtu", 1500)}  # fmt: skip
                self.links.append(port)
                mode = li["mode"]
                vlans = [li["vlan"]] if mode == "access" else li["vlans"]
                self.ports.append({"lab": lab["name"], "node": node, "iface": iface,
                                   "name": port["name"], "pps": PORT_PPS[mode],
                                   "vlan_key": "0" if mode == "access" else str(vlans[0]),
                                   })  # fmt: skip

    def stats(self, lab: str | None) -> list[dict[str, Any]]:
        t = time.monotonic() - self.started
        out = []
        for p in self.ports:
            if lab and p["lab"] != lab:
                continue
            n = int(t * p["pps"])
            c = {"packets": n, "bytes": n * 128}
            half = {"packets": n // 2, "bytes": n // 2 * 128}
            out.append({"lab": p["lab"], "node": p["node"], "iface": p["iface"],
                        "name": p["name"], "running": True, "error": "", "drops": 0,
                        **c, "from_node": half, "to_node": half, "pcap": None,
                        "vlans": {p["vlan_key"]: c}, "ethertypes": {"0x0800": c}})  # fmt: skip
        return out


def handle(fabric: Fabric, req: dict[str, Any]) -> dict[str, Any]:
    op, args = req.get("op"), req.get("args") or {}
    if op == "hello":
        caps = {c: True for c in ("net_admin", "sys_admin", "sys_ptrace", "net_raw")}
        return {"protocol": 1, "version": "fake", "capabilities": caps}
    if op == "list":
        prefix = f"ranlab:{args['lab']}/" if args.get("lab") else "ranlab:"
        return {"links": [li for li in fabric.links if li["alias"].startswith(prefix)]}
    if op == "capture_stats":
        return {"ports": fabric.stats(args.get("lab"))}
    raise LookupError(op)


def serve(sock: str, fabric: Fabric) -> None:
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            while header := self.rfile.read(4):
                (n,) = struct.unpack(">I", header)
                req = json.loads(self.rfile.read(n))
                try:
                    resp = {"id": req.get("id"), "ok": True, "result": handle(fabric, req)}
                except LookupError as e:
                    err = {"code": "ENOSYS", "errno": 38, "message": f"fake netd does not do {e}"}
                    resp = {"id": req.get("id"), "ok": False, "error": err}
                body = json.dumps(resp).encode()
                self.wfile.write(struct.pack(">I", len(body)) + body)

    if os.path.exists(sock):
        os.unlink(sock)
    # SIGTERM normally ends Python without running `finally`; make it an exit
    # that does, so the socket file is removed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with socketserver.ThreadingUnixStreamServer(sock, Handler) as srv:
        srv.daemon_threads = True
        print(f"fake-netd: listening on {sock} (a stand-in: changes nothing)", file=sys.stderr)
        try:
            srv.serve_forever()
        finally:
            os.unlink(sock)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--socket", required=True)
    ap.add_argument("--lab", action="append", default=[], help="a lab file to pretend is wired")
    args = ap.parse_args()
    serve(args.socket, Fabric([json.loads(Path(p).read_text()) for p in args.lab]))


if __name__ == "__main__":
    main()

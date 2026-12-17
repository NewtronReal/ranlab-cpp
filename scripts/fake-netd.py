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

Every captured port's counters grow at a steady, made-up rate.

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
import threading
import time
import zlib
from pathlib import Path
from typing import Any

PORT_PPS = {"access": 50.0, "trunk": 200.0}  # pretend rates, by port mode


def name(prefix: str, text: str) -> str:
    return f"{prefix}{zlib.crc32(text.encode()):08x}"


class Fabric:
    """Links by alias, like the kernel would hold them; captured ports by alias."""

    def __init__(self, dry: bool) -> None:
        self.dry = dry
        self.lock = threading.Lock()
        self.links: dict[str, dict[str, Any]] = {}
        self.ports: dict[str, dict[str, Any]] = {}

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
        self.links[alias] = link
        return {"name": link["name"], "changed": changed}

    def capture_start(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        alias = f"ranlab:{lab}/{node}/{iface}"
        if alias not in self.links:
            raise KeyError(f"no port {alias}")
        self.ports[alias] = {"lab": lab, "node": node, "iface": iface,
                             "started": time.monotonic()}  # fmt: skip
        return {"name": self.links[alias]["name"], "changed": True}

    def capture_stop(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        return {"changed": self.ports.pop(f"ranlab:{lab}/{node}/{iface}", None) is not None}

    def delete(self, alias: str) -> dict[str, Any]:
        self.ports.pop(alias, None)
        return {"changed": self.links.pop(alias, None) is not None}

    def teardown(self, lab: str) -> dict[str, Any]:
        gone = [a for a in self.links if a.startswith(f"ranlab:{lab}/")]
        for a in gone:
            self.ports.pop(a, None)
        return {"deleted": [self.links.pop(a)["name"] for a in gone]}

    def stats(self, lab: str | None) -> list[dict[str, Any]]:
        out = []
        for alias, p in self.ports.items():
            if lab and p["lab"] != lab:
                continue
            link = self.links[alias]
            n = int((time.monotonic() - p["started"]) * PORT_PPS[link["mode"]])
            c = {"packets": n, "bytes": n * 128}
            half = {"packets": n // 2, "bytes": n // 2 * 128}
            vlan_key = "0" if link["mode"] == "access" else str(link["vlans"][0])
            out.append({"lab": p["lab"], "node": p["node"], "iface": p["iface"],
                        "name": link["name"], "running": True, "error": "", "drops": 0,
                        **c, "from_node": half, "to_node": half, "pcap": None,
                        "vlans": {vlan_key: c}, "ethertypes": {"0x0800": c}})  # fmt: skip
        return out


CHANGES = {"ensure_switch", "ensure_port", "delete_switch", "delete_port", "teardown",
           "capture_start", "capture_stop"}  # fmt: skip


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
                except KeyError as e:
                    err = {"code": "ENOENT", "errno": 2, "message": str(e)}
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

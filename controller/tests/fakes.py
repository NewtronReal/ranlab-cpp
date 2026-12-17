"""Stateful fakes for Docker and netd, shared by the API tests."""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import Any

from ranlab_controller.netd import NetdError, NetdUnavailable
from ranlab_controller.runtime import NodeContainer


class FakeRuntime:
    def __init__(self) -> None:
        self.containers: dict[str, dict[str, NodeContainer]] = {}
        self._next_pid = 1000

    def ensure_network(self, lab: str) -> None:
        self.containers.setdefault(lab, {})

    def ensure_node(self, spec: Any) -> NodeContainer:
        lab = dict(spec.labels)["io.ranlab.lab"]
        nodes = self.containers.setdefault(lab, {})
        if spec.hostname not in nodes:
            self._next_pid += 1
            nodes[spec.hostname] = NodeContainer(
                node=spec.hostname, id=f"id-{spec.hostname}", name=spec.name, pid=self._next_pid
            )
        return nodes[spec.hostname]

    def image_command(self, image: str) -> tuple[str, ...]:
        return ("sleep", "infinity")

    def list_lab(self, lab: str) -> list[NodeContainer]:
        return sorted(self.containers.get(lab, {}).values(), key=lambda c: c.node)

    def remove_lab(self, lab: str) -> int:
        return len(self.containers.pop(lab, {}))


class FakeNetd:
    """Keeps links by alias, like the kernel would. ``block`` pauses ensure_switch."""

    def __init__(self) -> None:
        self.links: dict[str, dict[str, Any]] = {}
        self.captures: dict[str, dict[str, str]] = {}  # alias -> lab/node/iface
        self.impairments: dict[str, dict[str, Any]] = {}  # alias -> netem settings
        self.requests: list[dict[str, Any]] = []  # fabric changes asked for, in order
        self.stats: dict[str, dict[str, Any]] = {}  # alias -> counters a test sets
        self.pcap: dict[str, list[bytes]] = {}  # alias -> ring segments a test sets
        self.open_fds: list[tuple[int, int]] = []  # (fd, inode) handed out, for leak checks
        self.available = True
        self.fail_ports_with: str | None = None
        self.block: threading.Event | None = None
        self.entered = threading.Event()

    @contextmanager
    def session(self):
        if not self.available:
            raise NetdUnavailable("no ranlab-netd socket at /x; is ranlab-netd running?")
        yield self

    def hello(self) -> dict[str, Any]:
        caps = {"net_admin": True, "sys_admin": True, "sys_ptrace": True, "net_raw": True}
        return {"protocol": 1, "version": "fake", "capabilities": caps}

    def ensure_switch(self, lab: str, switch: str) -> dict[str, Any]:
        self.entered.set()
        if self.block is not None:
            self.block.wait(5)
        alias = f"ranlab:{lab}/{switch}"
        changed = alias not in self.links
        self.links.setdefault(alias, {"name": f"rlbr-{switch}", "alias": alias, "up": True})
        return {"name": self.links[alias]["name"], "changed": changed}

    def ensure_port(self, **a: Any) -> dict[str, Any]:
        self.requests.append({"op": "ensure_port", "args": a})
        if self.fail_ports_with:
            raise NetdError("ensure_port", self.fail_ports_with, 1, "refused by fake")
        alias = f"ranlab:{a['lab']}/{a['node']}/{a['iface']}"
        # Like netd: made exactly as asked (switch, VLANs, state); changed if anything differed.
        wiring = {k: a.get(k) for k in ("switch", "mode", "vlan", "vlans", "state")}
        old = self.links.get(alias)
        changed = old is None or old["wiring"] != wiring
        self.links[alias] = {"name": f"rl{a['node']}{a['iface']}", "alias": alias,
                             "up": a["state"] == "up", "wiring": wiring}  # fmt: skip
        return {"name": self.links[alias]["name"], "changed": changed}

    def list(self, lab: str | None = None) -> list[dict[str, Any]]:
        prefix = f"ranlab:{lab}/" if lab else "ranlab:"
        return [link for a, link in self.links.items() if a.startswith(prefix)]

    def ensure_impairment(self, **a: Any) -> dict[str, Any]:
        self.requests.append({"op": "ensure_impairment", "args": a})
        alias = f"ranlab:{a['lab']}/{a['node']}/{a['iface']}"
        if alias not in self.links:
            raise NetdError("ensure_impairment", "ENOENT", 2, "no such port")
        settings = {k: v for k, v in a.items() if k not in ("lab", "node", "iface")}
        changed = self.impairments.get(alias, {}) != settings
        if settings:
            self.impairments[alias] = settings
        else:
            self.impairments.pop(alias, None)
        return {"name": self.links[alias]["name"], "changed": changed}

    def capture_start(self, lab: str, node: str, iface: str) -> dict[str, Any]:
        alias = f"ranlab:{lab}/{node}/{iface}"
        self.captures.setdefault(alias, {"lab": lab, "node": node, "iface": iface})
        return {"name": self.links[alias]["name"], "changed": True}

    def capture_stats(self, lab: str | None = None) -> list[dict[str, Any]]:
        zero = {"packets": 0, "bytes": 0}
        base = {**zero, "drops": 0, "error": "", "from_node": zero, "to_node": zero,
                "vlans": {}, "ethertypes": {}, "running": True}  # fmt: skip
        return [
            {**base, **self.stats.get(a, {}), "name": self.links[a]["name"], **c}
            for a, c in self.captures.items()
            if lab is None or c["lab"] == lab
        ]

    def capture_window(self, lab: str, node: str, iface: str) -> list[tuple[int, int]]:
        alias = f"ranlab:{lab}/{node}/{iface}"
        if alias not in self.captures:
            raise NetdError("capture_window", "ENOENT", 2, "port is not captured")
        out = []
        for seg in self.pcap.get(alias, []):
            fd = os.memfd_create("seg")  # a real file, like netd's, with no name
            os.write(fd, seg + b"partial record")  # bytes past `size` must be ignored
            self.open_fds.append((fd, os.fstat(fd).st_ino))
            out.append((fd, len(seg)))
        return out

    def teardown(self, lab: str) -> list[str]:
        for a in [a for a in self.captures if a.startswith(f"ranlab:{lab}/")]:
            del self.captures[a]
        gone = [a for a in self.links if a.startswith(f"ranlab:{lab}/")]
        return [self.links.pop(a)["name"] for a in gone]

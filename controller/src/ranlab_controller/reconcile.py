"""Bringing a lab up and down: the reconciler.

``up`` is declarative: it makes the world match the lab file, and every step
is "ensure", never "create". Running it twice does nothing the second time,
and running it after a crash halfway finishes the job. The steps, in order:

1. Ask netd ``hello`` first, so a missing or under-privileged netd fails before
   any container starts.
2. Management network, then one container per node (we need their PIDs).
3. Switches (bridges), then ports: veth into the node's namespace, attached to
   the switch, with its VLANs and state.

``down`` removes containers first (their network namespaces die, and with them
the node ends of every veth), then asks netd to remove what is left.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .lab.models import Lab, Link
from .netd import NetdUnavailable
from .runtime import ContainerSpec, NodeContainer, container_spec


class Runtime(Protocol):
    def ensure_network(self, lab: str) -> None: ...
    def ensure_node(self, spec: ContainerSpec) -> NodeContainer: ...
    def image_command(self, image: str) -> tuple[str, ...]: ...
    def remove_lab(self, lab: str) -> int: ...


class Netd(Protocol):
    def hello(self) -> dict[str, Any]: ...
    def ensure_switch(self, lab: str, switch: str) -> dict[str, Any]: ...
    def ensure_port(self, **args: Any) -> dict[str, Any]: ...
    def teardown(self, lab: str) -> list[str]: ...


# What netd needs: NET_ADMIN to change links, SYS_ADMIN for setns() into a node,
# SYS_PTRACE to open /proc/<pid>/ns/net of a container's (root-owned) process.
REQUIRED_CAPABILITIES = ("net_admin", "sys_admin", "sys_ptrace")


def check_capabilities(hello: dict[str, Any]) -> None:
    caps = hello.get("capabilities", {})
    missing = [c for c in REQUIRED_CAPABILITIES if not caps.get(c)]
    if missing:
        names = ", ".join("CAP_" + c.upper() for c in missing)
        raise NetdUnavailable(
            f"ranlab-netd is running without {names}. Run it as root, or give the binary "
            "the capabilities once: sudo setcap "
            "cap_net_admin,cap_sys_admin,cap_sys_ptrace+ep <path to ranlab-netd>"
        )


@dataclass
class UpReport:
    containers: list[NodeContainer] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # human-readable, one per change


@dataclass
class DownReport:
    containers_removed: int = 0
    links_deleted: list[str] = field(default_factory=list)


def port_args(lab: Lab, link: Link, pid: int) -> dict[str, Any]:
    """The ensure_port request for one lab link (see proto/netd.md)."""
    args: dict[str, Any] = {
        "lab": lab.name,
        "node": link.node,
        "iface": link.iface,
        "switch": link.switch,
        "pid": pid,
        "mtu": link.mtu,
        "mode": link.mode,
        "state": link.state,
    }
    if link.mode == "access":
        args["vlan"] = link.vlan
    else:
        args["vlans"] = list(link.vlans or [])
    return args


def up(lab: Lab, runtime: Runtime, netd: Netd, init_binary: Path | None = None) -> UpReport:
    report = UpReport()
    check_capabilities(netd.hello())
    runtime.ensure_network(lab.name)
    pids: dict[str, int] = {}
    for node in lab.nodes:
        image_cmd: tuple[str, ...] = ()
        if init_binary is not None and node.command is None and node.image is not None:
            image_cmd = runtime.image_command(node.image)
        spec = container_spec(lab, node, init_binary=init_binary, image_command=image_cmd)
        c = runtime.ensure_node(spec)
        report.containers.append(c)
        pids[node.name] = c.pid
    for sw in lab.switches:
        r = netd.ensure_switch(lab.name, sw.name)
        if r["changed"]:
            report.changed.append(f"switch {sw.name} ({r['name']})")
    for link in lab.links:
        r = netd.ensure_port(**port_args(lab, link, pids[link.node]))
        if r["changed"]:
            report.changed.append(f"port {link.id} ({r['name']})")
    return report


def down(lab_name: str, runtime: Runtime, netd: Netd) -> DownReport:
    removed = runtime.remove_lab(lab_name)
    return DownReport(containers_removed=removed, links_deleted=netd.teardown(lab_name))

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


class Packages(Protocol):
    def resolve(self, ref: str) -> Any: ...  # -> packages.images.ResolvedPackage


class Agents(Protocol):  # agenthub.AgentHub
    def open_node(self, lab: str, node: str, log_level: str = "info") -> Path: ...
    def set_routes(self, lab: str, streams: list[Any]) -> None: ...
    def close_lab(self, lab: str) -> None: ...


def check_routes(lab: Lab, resolved: dict[str, Any]) -> None:
    """A route may only carry topics its consumer declares in ``consumes``.
    Image nodes have no manifest; putting them in a route is their consent."""
    for s in lab.streams:
        rp = resolved.get(s.to.node)
        if rp is None:
            continue
        accepted = rp.consumes or frozenset()
        refused = sorted(set(s.from_.topics) - accepted)
        if refused:
            raise LabError(
                f"stream {s.name}: {s.to.node} ({rp.ref}) doesn't consume "
                f"{', '.join(refused)} (its node.json consumes: "
                f"{', '.join(sorted(accepted)) or 'nothing'})"
            )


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
    def capture_start(self, lab: str, node: str, iface: str) -> dict[str, Any]: ...
    def ensure_impairment(self, **args: Any) -> dict[str, Any]: ...


# What netd needs: NET_ADMIN to change links, SYS_ADMIN for setns() into a node,
# SYS_PTRACE to open /proc/<pid>/ns/net of a container's (root-owned) process,
# NET_RAW for the packet sockets that capture every port.
REQUIRED_CAPABILITIES = ("net_admin", "sys_admin", "sys_ptrace", "net_raw")


def check_capabilities(hello: dict[str, Any]) -> None:
    caps = hello.get("capabilities", {})
    missing = [c for c in REQUIRED_CAPABILITIES if not caps.get(c)]
    if missing:
        names = ", ".join("CAP_" + c.upper() for c in missing)
        raise NetdUnavailable(
            f"ranlab-netd is running without {names}. Run it as root, or give the binary "
            "the capabilities once: sudo setcap "
            "cap_net_admin,cap_sys_admin,cap_sys_ptrace,cap_net_raw+ep <path to ranlab-netd>"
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


def impairment_args(lab: Lab, link: Link) -> dict[str, Any]:
    """The ensure_impairment request for one link: the lab's impairment for that
    port, or none (which makes netd remove any). Zero settings are left out."""
    args: dict[str, Any] = {"lab": lab.name, "node": link.node, "iface": link.iface}
    imp = next((i for i in lab.impairments if i.node == link.node and i.iface == link.iface), None)
    if imp is not None:
        for key, value in (
            ("delay_us", imp.delay_us),
            ("jitter_us", imp.jitter_us),
            ("loss_pct", imp.loss_pct),
            ("rate_mbit", imp.rate_mbit),
        ):
            if value:
                args[key] = value
    return args


class LabError(Exception):
    """The lab can't be brought up as written (e.g. a link to an undeclared interface)."""


def resolve_packages(lab: Lab, packages: Packages | None) -> dict[str, Any]:
    """Resolves every package node (store, capabilities, image) before anything starts."""
    resolved: dict[str, Any] = {}
    for node in lab.nodes:
        if node.package is None:
            continue
        if packages is None:
            raise LabError(
                f"node {node.name!r} uses package {node.package}, "
                "but no package store is configured"
            )
        rp = packages.resolve(node.package)
        for link in lab.links:
            if link.node == node.name and link.iface not in rp.interfaces:
                declared = ", ".join(sorted(rp.interfaces)) or "none"
                raise LabError(
                    f"link {link.node}.{link.iface}: {node.package} "
                    f"has no interface {link.iface!r} "
                    f"(declared: {declared})"
                )
        resolved[node.name] = rp
    return resolved


def up(
    lab: Lab,
    runtime: Runtime,
    netd: Netd,
    init_binary: Path | None = None,
    packages: Packages | None = None,
    agents: Agents | None = None,
) -> UpReport:
    report = UpReport()
    check_capabilities(netd.hello())
    resolved = resolve_packages(lab, packages)
    check_routes(lab, resolved)
    runtime.ensure_network(lab.name)
    if agents is not None:
        # Before the containers start: a consumer gets its routes in hello_reply.
        agents.set_routes(lab.name, lab.streams)
    pids: dict[str, int] = {}
    for node in lab.nodes:
        image_cmd: tuple[str, ...] = ()
        rp = resolved.get(node.name)
        if init_binary is not None and node.command is None and rp is None and node.image:
            image_cmd = runtime.image_command(node.image)
        if init_binary is not None and rp is not None and not rp.command:
            image_cmd = runtime.image_command(rp.image)
        agent_dir = None
        if agents is not None:
            level = (
                node.logging.level
                if node.logging is not None
                else (rp.log_level if rp is not None and rp.log_level else "info")
            )
            agent_dir = agents.open_node(lab.name, node.name, level)
        spec = container_spec(
            lab,
            node,
            init_binary=init_binary,
            image_command=image_cmd,
            package=rp,
            agent_dir=agent_dir,
        )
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
        # Always asked, so an impairment removed from the lab file is removed here.
        if netd.ensure_impairment(**impairment_args(lab, link))["changed"]:
            report.changed.append(f"impairment {link.id}")
        # Every port is captured (counters now, pcap rings later). Not a lab
        # change: a restarted capture worker doesn't make `up` report "changed".
        netd.capture_start(lab.name, link.node, link.iface)
    return report


def down(lab_name: str, runtime: Runtime, netd: Netd, agents: Agents | None = None) -> DownReport:
    removed = runtime.remove_lab(lab_name)
    links = netd.teardown(lab_name)
    if agents is not None:
        agents.close_lab(lab_name)  # after the containers: nothing is connected any more
    return DownReport(containers_removed=removed, links_deleted=links)

"""End-to-end fabric scenario: real ranlab-netd, real reconciler, fake containers.

Run inside `unshare --user --map-root-user --net` (test_netd_integration.py does
that). Nodes are `unshare --net sleep` processes standing in for containers;
FakeRuntime hands their PIDs to the reconciler exactly as DockerRuntime would.
Prints "SCENARIO OK" at the end; any failed check raises.

usage: netd_scenario.py NETD_BINARY WORKDIR
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from ranlab_controller import reconcile
from ranlab_controller.lab import parse
from ranlab_controller.netd import NetdClient, NetdError
from ranlab_controller.runtime import NodeContainer

LAB = {
    "schemaVersion": "0.1",
    "name": "scenario",
    "switches": [{"name": "sw0"}],
    "nodes": [{"name": n, "image": "unused", "command": ["x"]} for n in "abcd"],
    "links": [
        {"node": "a", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 100},
        {"node": "b", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 100},
        {"node": "c", "iface": "eth1", "switch": "sw0", "mode": "access", "vlan": 200},
        {
            "node": "d",
            "iface": "fh0",
            "switch": "sw0",
            "mode": "trunk",
            "vlans": [100, 200],
            "mtu": 9000,
        },
    ],
}


class FakeRuntime:
    def __init__(self) -> None:
        self.procs: dict[str, subprocess.Popen] = {}

    def ensure_network(self, lab: str) -> None:
        pass

    def ensure_node(self, spec) -> NodeContainer:
        p = self.procs.get(spec.hostname)
        if p is None:
            p = subprocess.Popen(["unshare", "--net", "sleep", "600"])
            self.procs[spec.hostname] = p
            time.sleep(0.1)  # let unshare create the namespace before we use the PID
        return NodeContainer(node=spec.hostname, id=str(p.pid), name=spec.name, pid=p.pid)

    def image_command(self, image: str) -> tuple[str, ...]:
        return ()

    def remove_lab(self, lab: str) -> int:
        for p in self.procs.values():
            p.kill()
            p.wait()
        n = len(self.procs)
        self.procs.clear()
        return n

    def sh(self, node: str, cmd: str) -> subprocess.CompletedProcess:
        pid = self.procs[node].pid
        return subprocess.run(
            ["nsenter", f"--net=/proc/{pid}/ns/net", "sh", "-c", cmd],
            capture_output=True,
            text=True,
        )


def check(cond: bool, what: str) -> None:
    print(("PASS  " if cond else "FAIL  ") + what, flush=True)
    if not cond:
        raise SystemExit(1)


def main() -> None:
    netd_bin, work = sys.argv[1], Path(sys.argv[2])
    sock = str(work / "netd.sock")
    netd = subprocess.Popen([netd_bin, "--socket", sock])
    rt = FakeRuntime()
    try:
        for _ in range(50):
            if Path(sock).exists():
                break
            time.sleep(0.05)
        lab = parse(json.dumps(LAB))
        with NetdClient(sock) as nd:
            hello = nd.hello()
            check(hello["capabilities"]["net_admin"], "netd has CAP_NET_ADMIN in the namespace")

            first = reconcile.up(lab, rt, nd)
            check(len(first.changed) == 5, f"first up: 5 changes ({len(first.changed)})")
            second = reconcile.up(lab, rt, nd)
            check(second.changed == [], f"second up: no changes ({second.changed})")

            rt.sh("a", "ip addr add 10.0.100.1/24 dev eth1")
            rt.sh("b", "ip addr add 10.0.100.2/24 dev eth1")
            rt.sh("c", "ip addr add 10.0.100.3/24 dev eth1")  # a's subnet, VLAN 200
            rt.sh("c", "ip addr add 10.0.200.3/24 dev eth1")
            rt.sh(
                "d",
                "ip link add link fh0 name fh0.100 type vlan id 100;"
                "ip link add link fh0 name fh0.200 type vlan id 200;"
                "ip link set fh0.100 up; ip link set fh0.200 up;"
                "ip addr add 10.0.100.4/24 dev fh0.100;"
                "ip addr add 10.0.200.4/24 dev fh0.200",
            )

            def ping(node: str, ip: str) -> bool:
                # Forget any earlier ARP attempt first. After a blocked ping the entry
                # stays INCOMPLETE and ARP retries only once a second, so a 1 s ping
                # right after a topology change could time out on stale state.
                rt.sh(node, f"ip neigh flush to {ip}")
                return rt.sh(node, f"ping -c1 -W1 {ip}").returncode == 0

            check(ping("a", "10.0.100.2"), "a -> b, same VLAN")
            check(not ping("a", "10.0.100.3"), "a -> c blocked, other VLAN, same subnet")
            check(ping("d", "10.0.100.1") and ping("d", "10.0.200.3"), "trunk d reaches both")
            check("mtu 9000" in rt.sh("d", "ip link show fh0").stdout, "trunk port MTU 9000")

            # Phase 22 gate: every port is captured, and the counters move on ping.
            def stats() -> dict[str, dict]:
                return {f"{p['node']}:{p['iface']}": p for p in nd.capture_stats("scenario")}

            before = stats()
            check(
                set(before) == {"a:eth1", "b:eth1", "c:eth1", "d:fh0"},
                f"4 captures {sorted(before)}",
            )
            check(all(p["running"] for p in before.values()), "every capture is running")
            for _ in range(3):
                ping("d", "10.0.200.3")  # tagged 200 on d's trunk, untagged on c's port
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                after = stats()
                # Each port has its own worker and ring, handing over a block within
                # 100 ms: wait for *every* port the check looks at, not just one.
                c_moved = after["c:eth1"]["packets"] >= before["c:eth1"]["packets"] + 6
                d_vlan200 = after["d:fh0"]["vlans"].get("200", {}).get("packets", 0)
                if c_moved and d_vlan200 >= 6:
                    break
                time.sleep(0.1)
            c_, d_ = after["c:eth1"], after["d:fh0"]
            check(c_["packets"] >= before["c:eth1"]["packets"] + 6, f"c's counters move {c_}")
            check(
                c_["to_node"]["packets"] >= 3 and c_["from_node"]["packets"] >= 3,
                "requests reach c, replies leave c",
            )
            check(
                d_["vlans"].get("200", {}).get("packets", 0) >= 6,
                f"d's trunk counts VLAN 200 {d_['vlans']}",
            )
            check(
                "200" not in c_["vlans"] and c_["ethertypes"]["0x0800"]["packets"] >= 6,
                "c's access port sees the same frames untagged, as IPv4",
            )
            check("200" not in after["a:eth1"]["vlans"], "a's port never carries VLAN 200")

            # Drift: someone moves c onto VLAN 100 by hand; up must put it back.
            c_port = next(
                link["name"]
                for link in nd.list("scenario")
                if link["alias"] == "ranlab:scenario/c/eth1"
            )
            subprocess.run(
                ["bridge", "vlan", "add", "dev", c_port, "vid", "100", "pvid", "untagged"],
                check=True,
            )
            check(ping("a", "10.0.100.3"), "after manual change, a reaches c (drift)")
            third = reconcile.up(lab, rt, nd)
            check(
                third.changed == [f"port c:eth1 ({c_port})"], f"up repairs drift: {third.changed}"
            )
            check(not ping("a", "10.0.100.3"), "isolation restored")

            # netd refuses its own namespace (here: our PID, same netns as netd).
            try:
                nd.ensure_port(
                    lab="scenario",
                    node="x",
                    iface="eth9",
                    switch="sw0",
                    pid=netd.pid,
                    mode="access",
                    vlan=5,
                )
                check(False, "own-namespace pid refused")
            except NetdError as e:
                check(
                    e.code == "EPERM" and "own network namespace" in e.message,
                    "own-namespace pid refused",
                )

            down = reconcile.down("scenario", rt, nd)
            check(down.containers_removed == 4, "down removed 4 nodes")
            check(nd.list("scenario") == [], f"nothing left ({down.links_deleted})")
            check(nd.capture_stats("scenario") == [], "down stopped the captures")
    finally:
        rt.remove_lab("scenario")
        netd.terminate()
        netd.wait(timeout=5)
    check(not Path(sock).exists(), "netd removed its socket on SIGTERM")
    print("SCENARIO OK")


if __name__ == "__main__":
    main()

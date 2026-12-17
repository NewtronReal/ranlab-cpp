// A two-node-vlan topology as the API returns it, for tests.
import type { Topology } from "../src/topology/graph";

export function topology(status = "deployed", overrides: Partial<Topology> = {}): Topology {
  const running = status === "deployed";
  const container = (n: string) =>
    running ? { name: `ranlab-x-${n}`, id: n, pid: 100, running: true } : null;
  const link = (node: string, vlan: number) => ({
    id: `${node}:eth1`, node, iface: "eth1", switch: "sw0", mode: "access", vlan, vlans: null,
    mtu: 1500, state: "up", impairment: null, port: running ? `rl${node}` : null, present: running, up: running,
  }); // prettier-ignore
  return {
    lab: "two-node-vlan",
    status,
    error: null,
    nodes: ["a", "b", "c"].map((n) => ({ name: n, image: "alpine:3.20", package: null,
                                          container: container(n) })), // prettier-ignore
    switches: [{ name: "sw0", bridge: running ? "rlbr-1" : null, present: running }],
    links: [link("a", 100), link("b", 100), link("c", 200)],
    warnings: [],
    ...overrides,
  };
}

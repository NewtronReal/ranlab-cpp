import { describe, expect, it } from "vitest";

import { COLUMN, formatRate, nodeHealth, toGraph } from "../src/topology/graph";
import { topology } from "./topology";

describe("toGraph", () => {
  it("lays out switches in the middle and nodes either side", () => {
    const { nodes } = toGraph(topology());
    const at = Object.fromEntries(nodes.map((n) => [n.id, n.position]));
    expect(at["switch:sw0"]).toEqual({ x: COLUMN, y: 0 });
    expect(at["node:a"]?.x).toBe(0);
    expect(at["node:b"]?.x).toBe(2 * COLUMN);
    expect(at["node:c"]?.x).toBe(0);
    expect(at["node:c"]?.y).toBeGreaterThan(at["node:a"]!.y);
    expect(toGraph(topology()).nodes).toEqual(nodes); // deterministic
  });

  it("labels links with interface and VLANs, and edges face the switch", () => {
    const trunk = topology("deployed");
    trunk.links[2] = { ...trunk.links[2]!, mode: "trunk", vlan: null, vlans: [100, 200] };
    const { edges } = toGraph(trunk);
    expect(edges.map((e) => e.label)).toEqual(["eth1 · VLAN 100", "eth1 · VLAN 100", "eth1 · trunk 100,200"]);
    const a = edges[0]!;
    expect([a.source, a.sourceHandle, a.target, a.targetHandle]).toEqual(["node:a", "right", "switch:sw0", "left"]);
    expect([edges[1]!.sourceHandle, edges[1]!.targetHandle]).toEqual(["left", "right"]); // b sits right
  });

  it("colours by status", () => {
    const g = (t: ReturnType<typeof topology>) =>
      Object.fromEntries(toGraph(t).nodes.map((n) => [n.id, (n.data as { health: string }).health]));
    expect(g(topology("deployed"))).toEqual({ "switch:sw0": "ok", "node:a": "ok", "node:b": "ok", "node:c": "ok" });
    expect(Object.values(g(topology("defined")))).toEqual(["idle", "idle", "idle", "idle"]);
    const broken = topology("deployed");
    broken.nodes[1] = { ...broken.nodes[1]!, container: null };
    expect(g(broken)["node:b"]).toBe("bad"); // should be running, isn't
    expect(nodeHealth("deploying", false)).toBe("busy");
  });

  it("marks links that are down or missing", () => {
    const t = topology("deployed");
    t.links[0] = { ...t.links[0]!, up: false }; // present but down
    t.links[1] = { ...t.links[1]!, present: false, up: false, port: null }; // should exist
    t.links[2] = { ...t.links[2]!, state: "down", up: false }; // taken down on purpose
    const cls = toGraph(t).edges.map((e) => e.className);
    expect(cls).toEqual(["link bad down", "link bad", "link bad down"]);
  });

  it("adds live rates to labels and animates busy links", () => {
    const { edges } = toGraph(topology(), { "a:eth1": { pps: 1520, bps: 12_300_000, drops_per_s: 2 } });
    expect(edges[0]!.label).toBe("eth1 · VLAN 100 · 1.5k pps · 12.3 Mb/s · 2 drops/s");
    expect(edges[0]!.animated).toBe(true);
    expect(edges[1]!.animated).toBe(false);
    expect(formatRate({ pps: 3, bps: 2_000, drops_per_s: 0 })).toBe("3 pps · 2 kb/s");
  });
});

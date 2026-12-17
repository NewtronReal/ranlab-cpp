import { describe, expect, it } from "vitest";

import { COLUMN, formatRate, handleTop, nodeHealth, toGraph } from "../src/topology/graph";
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
    expect([a.source, a.sourceHandle, a.target, a.targetHandle]).toEqual(["node:a", "port-0", "switch:sw0", "left-0"]);
    expect([edges[1]!.sourceHandle, edges[1]!.targetHandle]).toEqual(["port-0", "right-0"]); // b sits right
    expect(edges[2]!.targetHandle).toBe("left-1"); // c is below a, so below it on the switch
  });

  it("gives parallel links their own handles at both ends, so they don't overlap", () => {
    // fh-smoke's shape: a node with a fronthaul trunk and a management port, both
    // on sw0. One pair of handles would draw both edges (and labels) on top of
    // each other.
    const t = topology("deployed");
    const mgmt = { ...t.links[0]!, id: "a:mp0", iface: "mp0", vlan: 200 };
    t.links = [t.links[0]!, mgmt, t.links[1]!, t.links[2]!];
    const { nodes, edges } = toGraph(t);
    const byId = Object.fromEntries(edges.map((e) => [e.id, [e.sourceHandle, e.targetHandle]]));
    expect(byId["link:a:eth1"]).toEqual(["port-0", "left-0"]);
    expect(byId["link:a:mp0"]).toEqual(["port-1", "left-1"]);
    expect(byId["link:c:eth1"]).toEqual(["port-0", "left-2"]);
    expect(byId["link:b:eth1"]).toEqual(["port-0", "right-0"]);
    const data = (id: string) => nodes.find((n) => n.id === id)!.data;
    expect(data("node:a")).toMatchObject({ ports: 2 });
    expect(data("switch:sw0")).toMatchObject({ left: 3, right: 1 });
    // Every handle an edge names exists on its node.
    for (const e of edges) {
      expect(Number(e.sourceHandle!.split("-")[1])).toBeLessThan(data(e.source).ports as number);
      const [side, i] = e.targetHandle!.split("-");
      expect(Number(i)).toBeLessThan(data(e.target)[side!] as number);
    }
    expect([handleTop(0, 1), handleTop(0, 2), handleTop(1, 2)]).toEqual(["50%", `${100 / 3}%`, `${200 / 3}%`]);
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

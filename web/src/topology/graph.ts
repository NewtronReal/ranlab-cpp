// Topology → graph: a pure function from API state to nodes and edges, so all of
// the "what colour, what label, where" decisions are testable without a browser.
//
// Layout is deterministic and simple: switches in a middle column, lab nodes
// alternating left and right of them, in lab-file order. The same lab always
// draws the same way, which matters more in a lab tool than a clever layout.
import { impairmentLabel } from "./linkPatch";
import type { Edge, Node } from "@xyflow/react";

import type { Schemas } from "../api/client";

export type Topology = Schemas["Topology"];
export type Health = "ok" | "busy" | "bad" | "idle";

export interface PortRate {
  pps: number;
  bps: number;
  drops_per_s: number;
}

export interface LabNodeData extends Record<string, unknown> {
  lab: string;
  name: string;
  detail: string; // image or package
  health: Health;
  side: "left" | "right";
  ports: number; // one handle per port, spread along the side facing the switches
}

export interface SwitchData extends Record<string, unknown> {
  name: string;
  bridge: string | null;
  health: Health;
  left: number; // handles on each side: one per link arriving there
  right: number;
}

// Where along a side handle i of n sits, as a CSS top: spread evenly, so two
// links between the same node and switch are two curves, with two labels.
export function handleTop(i: number, n: number): string {
  return `${(100 * (i + 1)) / (n + 1)}%`;
}

export const COLUMN = 460; // room for a trunk label with rates between a node and its switch
export const ROW = 130;

// How a lab node is doing, derived from the lab's status and its container.
export function nodeHealth(labStatus: string, running: boolean | undefined): Health {
  if (running) return "ok";
  if (labStatus === "deploying" || labStatus === "destroying") return "busy";
  if (labStatus === "deployed" || labStatus === "failed") return "bad"; // should run, doesn't
  return "idle"; // defined: nothing is expected to run yet
}

export function presentHealth(labStatus: string, present: boolean): Health {
  if (present) return "ok";
  if (labStatus === "deploying" || labStatus === "destroying") return "busy";
  return labStatus === "deployed" ? "bad" : "idle";
}

export function vlanLabel(link: Topology["links"][number]): string {
  if (link.mode === "access") return `VLAN ${link.vlan ?? "?"}`;
  return `trunk ${(link.vlans ?? []).join(",")}`;
}

export function formatRate(r: PortRate | undefined): string {
  if (!r) return "";
  const pps = r.pps >= 1000 ? `${(r.pps / 1000).toFixed(1)}k pps` : `${Math.round(r.pps)} pps`;
  const bits = r.bps >= 1e9 ? `${(r.bps / 1e9).toFixed(2)} Gb/s`
    : r.bps >= 1e6 ? `${(r.bps / 1e6).toFixed(1)} Mb/s`
    : `${Math.round(r.bps / 1e3)} kb/s`; // prettier-ignore
  const drops = r.drops_per_s > 0 ? ` · ${Math.round(r.drops_per_s)} drops/s` : "";
  return `${pps} · ${bits}${drops}`;
}

export function portKey(node: string, iface: string) {
  return `${node}:${iface}`;
}

export function toGraph(
  topo: Topology,
  rates: Record<string, PortRate> = {},
): { nodes: Node[]; edges: Edge[] } {
  const switchY = (i: number) => i * ROW * 1.5;
  const nodes: Node[] = topo.switches.map((s, i) => ({
    id: `switch:${s.name}`,
    type: "switch",
    position: { x: COLUMN, y: switchY(i) },
    data: { name: s.name, bridge: s.bridge, health: presentHealth(topo.status, s.present), left: 0, right: 0 },
  }));
  const linksOf = (node: string) => topo.links.filter((l) => l.node === node);
  topo.nodes.forEach((n, i) => {
    const side = i % 2 === 0 ? "left" : "right";
    nodes.push({
      id: `node:${n.name}`,
      type: "labNode",
      position: { x: side === "left" ? 0 : 2 * COLUMN, y: Math.floor(i / 2) * ROW },
      data: {
        lab: topo.lab,
        name: n.name,
        detail: n.package ?? n.image ?? "",
        health: nodeHealth(topo.status, n.container?.running),
        side,
        ports: linksOf(n.name).length,
      } satisfies LabNodeData,
    });
  });
  const sideOf = new Map(nodes.map((n) => [n.id, (n.data as Partial<LabNodeData>).side]));
  const rowOf = new Map(nodes.map((n) => [n.id, n.position.y]));
  // Switch-side handles, per side, ordered top to bottom by the far end (node row,
  // then port), so the curves fan out without crossing.
  const arrival = new Map<string, number>(); // link id -> index on its switch side
  for (const sw of topo.switches) {
    for (const side of ["left", "right"] as const) {
      const here = topo.links
        .filter((l) => l.switch === sw.name && sideOf.get(`node:${l.node}`) === side)
        .map((l) => ({ l, y: rowOf.get(`node:${l.node}`) ?? 0, port: linksOf(l.node).indexOf(l) }))
        .sort((a, b) => a.y - b.y || a.port - b.port);
      here.forEach(({ l }, i) => arrival.set(l.id, i));
      const data = nodes.find((n) => n.id === `switch:${sw.name}`)!.data as SwitchData;
      data[side] = here.length;
    }
  }
  const edges: Edge[] = topo.links.map((l) => {
    const down = l.state === "down" || (l.present && !l.up);
    const health: Health = down ? "bad" : presentHealth(topo.status, l.present);
    const rate = formatRate(rates[portKey(l.node, l.iface)]);
    const left = sideOf.get(`node:${l.node}`) === "left";
    return {
      id: `link:${l.id}`,
      // Edges point from the node towards the switch, leaving on the facing side.
      source: `node:${l.node}`,
      sourceHandle: `port-${linksOf(l.node).indexOf(l)}`,
      target: `switch:${l.switch}`,
      targetHandle: `${left ? "left" : "right"}-${arrival.get(l.id) ?? 0}`,
      label: [`${l.iface} · ${vlanLabel(l)}`, impairmentLabel(l.impairment), rate]
        .filter(Boolean)
        .join(" · "),
      className: `link ${health}${down ? " down" : ""}`,
      animated: Boolean(rates[portKey(l.node, l.iface)]?.pps),
      data: { link: l },
    };
  });
  return { nodes, edges };
}

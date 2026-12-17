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
}

export interface SwitchData extends Record<string, unknown> {
  name: string;
  bridge: string | null;
  health: Health;
}

export const COLUMN = 360;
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
    data: { name: s.name, bridge: s.bridge, health: presentHealth(topo.status, s.present) },
  }));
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
      } satisfies LabNodeData,
    });
  });
  const sideOf = new Map(nodes.map((n) => [n.id, (n.data as Partial<LabNodeData>).side]));
  const edges: Edge[] = topo.links.map((l) => {
    const down = l.state === "down" || (l.present && !l.up);
    const health: Health = down ? "bad" : presentHealth(topo.status, l.present);
    const rate = formatRate(rates[portKey(l.node, l.iface)]);
    const left = sideOf.get(`node:${l.node}`) === "left";
    return {
      id: `link:${l.id}`,
      // Edges point from the node towards the switch, leaving on the facing side.
      source: `node:${l.node}`,
      sourceHandle: left ? "right" : "left",
      target: `switch:${l.switch}`,
      targetHandle: left ? "left" : "right",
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

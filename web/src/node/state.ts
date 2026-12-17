// A node's live state, folded from its events (proto/agent.md, "Events the hub
// publishes"). Pure: (state, event) → state. The page feeds it the node's recent
// history from REST and then the live stream; seq dedupes the overlap.
import type { ApiEvent } from "../api/client";

export type StageStatus = "pending" | "running" | "ok" | "failed";

export interface Stage {
  name: string;
  status: StageStatus;
  detail: Record<string, unknown> | null;
  started: string | null; // ts of "running"
  ended: string | null; // ts of "ok" / "failed"
}

export interface Point {
  seq: number;
  ts: string;
  value: number;
}

export interface Series {
  key: string; // name + labels
  name: string;
  labels: Record<string, string>;
  points: Point[];
}

export interface LogLine {
  seq: number;
  ts: string;
  level: string;
  message: string;
  fields: Record<string, unknown>;
}

export interface Agent {
  state: "unknown" | "connected" | "disconnected";
  sdk?: string;
  version?: string;
  pid?: number;
  reason?: string;
  drops: number;
}

export interface NodeState {
  lastSeq: number;
  container: "unknown" | "running" | "removed";
  agent: Agent;
  stages: Stage[]; // first-seen order: the order the node walks them
  metrics: Record<string, Series>;
  logs: LogLine[];
  registry: number; // bumped on node.registry / connect: refetch the catalog
}

export const MAX_POINTS = 120;
export const MAX_LOGS = 300;
export const TOPICS = ["node.status", "node.agent", "node.stage", "node.metric", "node.log",
                       "node.registry"]; // prettier-ignore

export const initial: NodeState = {
  lastSeq: 0,
  container: "unknown",
  agent: { state: "unknown", drops: 0 },
  stages: [],
  metrics: {},
  logs: [],
  registry: 0,
};

export function seriesKey(name: string, labels: Record<string, string>): string {
  const l = Object.keys(labels)
    .sort()
    .map((k) => `${k}=${labels[k]}`)
    .join(",");
  return l ? `${name}{${l}}` : name;
}

type Data = Record<string, unknown>;
const str = (v: unknown) => (typeof v === "string" ? v : undefined);

export function reduce(s: NodeState, e: ApiEvent): NodeState {
  if (e.seq <= s.lastSeq) return s; // already applied (REST and stream overlap)
  const d = e.data as Data;
  const next = { ...s, lastSeq: e.seq };
  switch (e.topic) {
    case "node.status":
      return { ...next, container: d.state === "running" ? "running" : "removed" };
    case "node.agent":
      if (d.state === "drops") {
        return { ...next, agent: { ...s.agent, drops: s.agent.drops + Number(d.drops ?? 0) } };
      }
      if (d.state === "connected") {
        // A new SDK session: the node starts its stages again.
        const agent: Agent = { state: "connected", drops: 0 };
        if (str(d.sdk)) agent.sdk = str(d.sdk)!;
        if (str(d.version)) agent.version = str(d.version)!;
        if (typeof d.pid === "number") agent.pid = d.pid;
        return { ...next, agent, stages: [], registry: s.registry + 1 };
      }
      return {
        ...next,
        agent: { ...s.agent, state: "disconnected", reason: str(d.reason) ?? "" },
      };
    case "node.stage": {
      const name = String(d.name);
      const status = String(d.status) as StageStatus;
      const old = s.stages.find((x) => x.name === name);
      const stage: Stage = {
        name,
        status,
        detail: (d.detail as Record<string, unknown> | undefined) ?? old?.detail ?? null,
        started: status === "running" ? e.ts : (old?.started ?? null),
        ended: status === "ok" || status === "failed" ? e.ts : null,
      };
      const stages = old ? s.stages.map((x) => (x === old ? stage : x)) : [...s.stages, stage];
      return { ...next, stages };
    }
    case "node.metric": {
      const value = Number(d.value);
      if (!Number.isFinite(value)) return next;
      const labels = (d.labels as Record<string, string> | undefined) ?? {};
      const name = String(d.name);
      const key = seriesKey(name, labels);
      const old = s.metrics[key];
      const points = [...(old?.points ?? []), { seq: e.seq, ts: e.ts, value }].slice(-MAX_POINTS);
      return { ...next, metrics: { ...s.metrics, [key]: { key, name, labels, points } } };
    }
    case "node.log": {
      const line: LogLine = {
        seq: e.seq,
        ts: e.ts,
        level: String(d.level ?? "info"),
        message: String(d.message ?? ""),
        fields: (d.fields as Record<string, unknown> | undefined) ?? {},
      };
      return { ...next, logs: [...s.logs, line].slice(-MAX_LOGS) };
    }
    case "node.registry":
      return { ...next, registry: s.registry + 1 };
    default:
      return next;
  }
}

export function durationMs(st: Stage, now: number): number | null {
  if (!st.started) return null;
  const end = st.ended ? Date.parse(st.ended) : now;
  return Math.max(0, end - Date.parse(st.started));
}

export const LEVELS = ["debug", "info", "warn", "error"];
export function atLeast(level: string, min: string): boolean {
  return LEVELS.indexOf(level) >= LEVELS.indexOf(min);
}

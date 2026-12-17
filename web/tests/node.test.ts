import { describe, expect, it } from "vitest";

import type { ApiEvent } from "../src/api/client";
import { cell, columns } from "../src/node/render";
import { argsFrom, fieldsFor } from "../src/node/schemaForm";
import { atLeast, durationMs, initial, MAX_LOGS, MAX_POINTS, reduce, seriesKey } from "../src/node/state";

let seq = 0;
const ev = (topic: string, data: Record<string, unknown>, ts = "2026-01-01T00:00:00Z"): ApiEvent =>
  ({ seq: ++seq, ts, topic, lab: "l", node: "n", data }) as ApiEvent;
const fold = (events: ApiEvent[]) => events.reduce(reduce, initial);

describe("the node reducer", () => {
  it("tracks stages in first-seen order with start and end times", () => {
    const s = fold([
      ev("node.stage", { name: "boot", status: "running" }, "2026-01-01T00:00:00Z"),
      ev("node.stage", { name: "boot", status: "ok" }, "2026-01-01T00:00:01.5Z"),
      ev("node.stage", { name: "sync", status: "running" }, "2026-01-01T00:00:02Z"),
      ev("node.stage", { name: "sync", status: "failed", detail: { why: "no PTP" } }, "2026-01-01T00:00:05Z"),
    ]); // prettier-ignore
    expect(s.stages.map((x) => [x.name, x.status])).toEqual([["boot", "ok"], ["sync", "failed"]]);
    expect(durationMs(s.stages[0]!, 0)).toBe(1500);
    expect(s.stages[1]!.detail).toEqual({ why: "no PTP" });
    const running = fold([ev("node.stage", { name: "x", status: "running" }, "2026-01-01T00:00:00Z")]);
    expect(durationMs(running.stages[0]!, Date.parse("2026-01-01T00:00:04Z"))).toBe(4000);
  });

  it("drops repeats by seq, so REST history and the stream can overlap", () => {
    const a = ev("node.log", { level: "info", message: "one" });
    const s = [a, a, ev("node.log", { level: "info", message: "two" }), a].reduce(reduce, initial);
    expect(s.logs.map((l) => l.message)).toEqual(["one", "two"]);
  });

  it("keeps a series per name and labels, bounded", () => {
    let s = initial;
    for (let i = 0; i < MAX_POINTS + 5; i++) {
      s = reduce(s, ev("node.metric", { name: "off", value: i, labels: { port: "fh0" } }));
    }
    s = reduce(s, ev("node.metric", { name: "off", value: 7, labels: { port: "fh1" } }));
    s = reduce(s, ev("node.metric", { name: "off", value: "NaN?" }));
    const fh0 = s.metrics[seriesKey("off", { port: "fh0" })]!;
    expect(fh0.points).toHaveLength(MAX_POINTS);
    expect(fh0.points.at(-1)!.value).toBe(MAX_POINTS + 4);
    expect(Object.keys(s.metrics)).toEqual(["off{port=fh0}", "off{port=fh1}"]);
    expect(seriesKey("m", { b: "2", a: "1" })).toBe("m{a=1,b=2}");
  });

  it("bounds the log", () => {
    let s = initial;
    for (let i = 0; i < MAX_LOGS + 3; i++) s = reduce(s, ev("node.log", { level: "info", message: `${i}` }));
    expect(s.logs).toHaveLength(MAX_LOGS);
    expect(s.logs[0]!.message).toBe("3");
    expect(atLeast("warn", "info")).toBe(true);
    expect(atLeast("debug", "info")).toBe(false);
  });

  it("follows the SDK session: a reconnect starts the stages again and refreshes the catalog", () => {
    const s = fold([
      ev("node.agent", { state: "connected", sdk: "python", version: "0.1", pid: 7 }),
      ev("node.stage", { name: "boot", status: "ok" }),
      ev("node.agent", { state: "drops", drops: 3 }),
      ev("node.agent", { state: "drops", drops: 2 }),
    ]);
    expect(s.agent).toEqual({ state: "connected", sdk: "python", version: "0.1", pid: 7, drops: 5 });
    const gone = reduce(s, ev("node.agent", { state: "disconnected", reason: "eof" }));
    expect(gone.agent.state).toBe("disconnected");
    expect(gone.stages).toHaveLength(1); // the last run stays visible
    const back = reduce(gone, ev("node.agent", { state: "connected", sdk: "python", version: "0.1", pid: 9 }));
    expect(back.stages).toEqual([]);
    expect(back.registry).toBe(s.registry + 1);
    expect(reduce(back, ev("node.registry", {})).registry).toBe(back.registry + 1);
    expect(reduce(back, ev("node.status", { state: "removed" })).container).toBe("removed");
  });
});

describe("ui hint helpers", () => {
  it("collects table columns from the schema, then every row", () => {
    const schema = { type: "array", items: { properties: { b: {}, a: {} } } };
    expect(columns([{ a: 1, c: 2 }, { d: 3 }], schema)).toEqual(["b", "a", "c", "d"]);
    expect(columns([{ x: 1 }])).toEqual(["x"]);
    expect([cell(null), cell(true), cell({ a: 1 })]).toEqual(["", "true", '{"a":1}']);
  });
});

describe("schema forms", () => {
  const schema = {
    type: "object",
    properties: { cc: { type: "integer", minimum: 0, maximum: 7 }, note: { type: "string" } },
    required: ["cc"],
  };

  it("makes fields from flat object schemas only", () => {
    expect(fieldsFor(schema)!.map((f) => [f.name, f.type, f.required])).toEqual([
      ["cc", "integer", true],
      ["note", "string", false],
    ]);
    expect(fieldsFor(undefined)).toEqual([]);
    expect(fieldsFor({ type: "object", properties: { x: { type: "array" } } })).toBeNull();
    expect(fieldsFor({ type: "string" })).toBeNull();
  });

  it("parses and checks values, leaving empty optional fields out", () => {
    const f = fieldsFor(schema)!;
    expect(argsFrom(f, { cc: "3" })).toEqual({ cc: 3 });
    expect(argsFrom(f, { cc: "0", note: " hi " })).toEqual({ cc: 0, note: "hi" });
    expect(() => argsFrom(f, {})).toThrow("cc is required");
    expect(() => argsFrom(f, { cc: "1.5" })).toThrow("an integer");
    expect(() => argsFrom(f, { cc: "9" })).toThrow("≤ 7");
    expect(() => argsFrom(f, { cc: "x" })).toThrow("an integer");
  });
});

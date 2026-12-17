import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { makeClient } from "../src/api/client";
import { App } from "../src/App";
import { REFRESH_MS } from "../src/views/NodePage";
import { asWebSocket, FakeWebSocket, fakeFetch } from "./fakes";

const ev = (seq: number, topic: string, data: Record<string, unknown>) => ({
  seq, ts: `2026-01-01T00:00:0${seq % 10}Z`, topic, lab: "lab1", node: "ru1", data,
}); // prettier-ignore

const catalog = [
  { node: "ru1", source: "sdk", kind: "inspector", name: "sections", protocol: "ranlab", ui: "table",
    outputSchema: { type: "array" } },
  { node: "ru1", source: "sdk", kind: "inspector", name: "carrier", protocol: "ranlab", ui: "kv" },
  { node: "ru1", source: "sdk", kind: "action", name: "reset_carrier", protocol: "ranlab",
    inputSchema: { type: "object", properties: { cc: { type: "integer", minimum: 0, maximum: 7 } } } },
]; // prettier-ignore

describe("the node page", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.location.hash = "#/labs/lab1/nodes/ru1";
  });
  afterEach(() => {
    window.location.hash = "";
    vi.useRealTimers();
  });

  it("shows history, then live stages, metrics and logs", async () => {
    const f = fakeFetch({
      "GET /api/v1/events": {
        body: {
          events: [
            ev(3, "node.agent", { state: "connected", sdk: "python", version: "0.1.0", pid: 5 }),
            ev(4, "node.stage", { name: "boot", status: "running" }),
          ],
          last_seq: 4,
        },
      },
      "GET /api/v1/labs/lab1/nodes/ru1/apis": { body: [] },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    expect((await screen.findByTestId("stage-boot")).textContent).toContain("running");
    expect(screen.getByText(/SDK python 0.1.0/)).toBeTruthy();
    // History came from one request: this node, newest first, and the position.
    const q = new URLSearchParams(f.calls[0]!.split("?")[1]);
    expect([q.get("lab"), q.get("node"), q.get("newest"), q.get("limit")]).toEqual(["lab1", "ru1", "true", "1000"]);
    const ws = FakeWebSocket.last();
    expect([ws.query().get("after"), ws.query().get("node")]).toEqual(["4", "ru1"]);

    act(() => {
      ws.send(ev(4, "node.stage", { name: "boot", status: "running" })); // repeat: ignored
      ws.send(ev(5, "node.stage", { name: "boot", status: "ok" }));
      ws.send(ev(6, "node.metric", { name: "ptp_offset_ns", value: 12.5, labels: { port: "fh0" } }));
      ws.send(ev(7, "node.log", { level: "warn", message: "interface missing", fields: { iface: "fh0" } }));
      ws.send(ev(8, "node.log", { level: "debug", message: "chatty" }));
    });
    expect(screen.getByTestId("stage-boot").textContent).toContain("ok");
    expect(screen.getAllByRole("listitem").filter((li) => li.dataset.testid === "stage-boot")).toHaveLength(1);
    expect(screen.getByTestId("metric-ptp_offset_ns{port=fh0}").textContent).toContain("12.5");
    const logs = screen.getByRole("list", { name: "logs" });
    expect(logs.textContent).toContain("interface missing");
    expect(logs.textContent).not.toContain("chatty"); // below the default level
    fireEvent.change(screen.getByLabelText("minimum level"), { target: { value: "debug" } });
    expect(logs.textContent).toContain("chatty");
  });

  it("renders inspectors by ui hint, keeps them live, and runs actions from a schema form", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let cc = 0;
    const invoked: unknown[] = [];
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs/lab1/nodes/ru1/apis": { body: catalog },
      "POST /api/v1/labs/lab1/nodes/ru1/invoke": (_url, text) => {
        const req = JSON.parse(text) as { kind: string; name: string; args: { cc?: number } };
        invoked.push(req);
        if (req.name === "reset_carrier") {
          cc = req.args.cc ?? 0;
          return { body: { lab: "lab1", node: "ru1", kind: "action", name: req.name, result: { ok: true } } };
        }
        const result = req.name === "sections"
          ? [0, 1].map((i) => ({ section: i, cc, prb_start: i * 68 }))
          : { stage: "run", carrier_cc: cc };
        return { body: { lab: "lab1", node: "ru1", kind: "inspector", name: req.name, result } };
      },
    }); // prettier-ignore
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    const table = await screen.findByTestId("inspector-sections");
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(3)); // header + 2
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["section", "cc", "prb_start"]);
    const kv = screen.getByTestId("inspector-carrier");
    await waitFor(() => expect(kv.querySelector("dl")?.textContent).toContain("carrier_cc0"));

    const form = screen.getByTestId("action-reset_carrier");
    fireEvent.change(within(form).getByLabelText(/cc/), { target: { value: "9" } });
    fireEvent.click(within(form).getByRole("button", { name: "Run" }));
    expect((await within(form).findByRole("alert")).textContent).toContain("≤ 7"); // checked before sending
    fireEvent.change(within(form).getByLabelText(/cc/), { target: { value: "3" } });
    fireEvent.click(within(form).getByRole("button", { name: "Run" }));
    await waitFor(() => expect(invoked).toContainEqual(expect.objectContaining({ kind: "action", args: { cc: 3 } })));

    // "live": the inspectors are asked again, and the table follows the node's state.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS + 50);
    });
    await waitFor(() => expect(within(table).getAllByRole("cell")[1]!.textContent).toBe("3"));
    expect(kv.querySelector("dl")?.textContent).toContain("carrier_cc3");

    // Unticking "live" stops the polling.
    fireEvent.click(within(table).getByRole("checkbox"));
    const before = invoked.filter((r) => (r as { name: string }).name === "sections").length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3 * REFRESH_MS);
    });
    expect(invoked.filter((r) => (r as { name: string }).name === "sections").length).toBe(before + 1); // the one on toggle
  });

  it("falls back to JSON when a result doesn't fit its hint", async () => {
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs/lab1/nodes/ru1/apis": { body: [catalog[0]] },
      "POST /api/v1/labs/lab1/nodes/ru1/invoke": {
        body: { lab: "lab1", node: "ru1", kind: "inspector", name: "sections", result: { not: "rows" } },
      },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    const panel = await screen.findByTestId("inspector-sections");
    await waitFor(() => expect(panel.querySelector("pre")?.textContent).toContain('"not": "rows"'));
  });
});

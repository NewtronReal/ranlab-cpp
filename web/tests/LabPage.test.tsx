import { act, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { makeClient } from "../src/api/client";
import { App } from "../src/App";
import { asWebSocket, FakeWebSocket, fakeFetch } from "./fakes";
import { topology } from "./topology";

describe("the lab page", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.location.hash = "#/labs/two-node-vlan";
  });
  afterEach(() => {
    window.location.hash = "";
  });

  it("draws the topology and follows status and port rates live", async () => {
    let status = "defined";
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 7 } },
      "GET /api/v1/labs/two-node-vlan/topology": () => ({ body: topology(status) }),
      "GET /api/v1/labs/two-node-vlan/ports": { body: [] },
    });
    render(
      <App client={makeClient("http://api.test", f.fetch)}
           stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />, // prettier-ignore
    );
    expect(await screen.findByTestId("node-a")).toBeTruthy();
    expect(screen.getByTestId("switch-sw0").textContent).toContain("not created");
    expect(screen.getByTestId("node-a").className).toContain("idle");
    const ws = FakeWebSocket.last();
    expect(ws.query().get("lab")).toBe("two-node-vlan");
    expect(ws.query().get("after")).toBe("7");
    expect(ws.query().getAll("topic")).toEqual(["lab.status", "node.agent", "port.stats"]);

    status = "deployed";
    act(() => ws.send({ seq: 8, ts: "t", topic: "lab.status", lab: "two-node-vlan", node: null,
                        data: { status: "deployed", error: null } })); // prettier-ignore
    await screen.findByText("rlbr-1");
    expect(screen.getByTestId("node-a").className).toContain("ok");

    act(() => ws.send({ seq: 9, ts: "t", topic: "port.stats", lab: "two-node-vlan", node: "c",
                        data: { iface: "eth1", pps: 40, bps: 64_000, drops_per_s: 0 } })); // prettier-ignore
    const row = screen.getByTestId("port-c:eth1");
    expect(within(row).getByText("40 pps · 64 kb/s")).toBeTruthy();
    expect(within(row).getByText("VLAN 200")).toBeTruthy();
    expect(within(row).getByText("up")).toBeTruthy();
    // A rate update is applied in place: no extra topology request.
    expect(f.calls.filter((c) => c.includes("/topology"))).toHaveLength(2);
  });

  it("shows warnings and a missing lab", async () => {
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs/two-node-vlan/topology": {
        body: topology("deployed", { warnings: ["netd: no ranlab-netd socket"] }),
      },
      "GET /api/v1/labs/two-node-vlan/ports": { body: [] },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    expect(await screen.findByText("netd: no ranlab-netd socket")).toBeTruthy();

    window.location.hash = "#/labs/nope";
    const g = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs/nope/topology": {
        status: 404, body: { type: "about:blank", title: "Not Found", status: 404, detail: "no lab named 'nope'" },
      },
      "GET /api/v1/labs/nope/ports": { body: [] },
    }); // prettier-ignore
    render(<App client={makeClient("http://api.test", g.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    expect((await screen.findByRole("alert")).textContent).toContain("no lab named 'nope'");
  });
});

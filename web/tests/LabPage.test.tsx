import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
    expect(ws.query().getAll("topic")).toEqual(["lab.status", "node.agent", "link.changed", "port.stats"]);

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

  it("edits a link: sends only the change, shows the result, refetches", async () => {
    let topo = topology("deployed");
    const sent: unknown[] = [];
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs/two-node-vlan/topology": () => ({ body: topo }),
      "GET /api/v1/labs/two-node-vlan/ports": { body: [] },
      // openapi-fetch percent-encodes path parameters: ":" is sent as %3A.
      "PATCH /api/v1/labs/two-node-vlan/links/c%3Aeth1": (_url, body) => {
        const patch = JSON.parse(body);
        sent.push(patch);
        if (patch.switch === "sw9") {
          return { status: 422, body: { type: "about:blank", title: "Invalid", status: 422,
            detail: "the change leaves the lab with 1 problem(s)",
            problems: [{ path: "/links/2/switch", message: "unknown switch 'sw9'" }] } }; // prettier-ignore
        }
        topo = topology("deployed");
        topo.links[2] = { ...topo.links[2]!, vlan: 100, impairment: { delayUs: 500 } };
        return { body: { lab: "two-node-vlan", link: {}, impairment: { delayUs: 500 },
                         applied: true, changed: true } }; // prettier-ignore
      },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    fireEvent.click(await screen.findByRole("button", { name: "edit c:eth1" }));
    const form = screen.getByRole("form", { name: "edit c:eth1" });
    const field = (name: string) => within(form).getByLabelText(name) as HTMLInputElement;
    expect(field("VLAN").value).toBe("200");

    // A bad value never reaches the server.
    fireEvent.change(field("VLAN"), { target: { value: "5000" } });
    fireEvent.click(within(form).getByRole("button", { name: "Apply" }));
    expect(within(form).getByRole("alert").textContent).toContain("1 to 4094");
    expect(sent).toEqual([]);

    fireEvent.change(field("VLAN"), { target: { value: "100" } });
    fireEvent.change(field("Delay (µs)"), { target: { value: "500" } });
    fireEvent.click(within(form).getByRole("button", { name: "Apply" }));
    expect((await screen.findByRole("status")).textContent).toBe("c:eth1: the port changed");
    expect(sent).toEqual([{ vlan: 100, impairment: { delayUs: 500 } }]);
    const row = screen.getByTestId("port-c:eth1");
    expect(await within(row).findByText("VLAN 100")).toBeTruthy();
    expect(within(row).getByText("+500 µs")).toBeTruthy();
    expect(screen.queryByRole("form")).toBeNull();

    // The server's problems are shown in the form, which stays open.
    fireEvent.click(screen.getByRole("button", { name: "edit c:eth1" }));
    const again = screen.getByRole("form", { name: "edit c:eth1" });
    const sw = within(again).getByLabelText("Switch") as HTMLSelectElement;
    sw.append(new Option("sw9", "sw9")); // a switch the lab doesn't have
    fireEvent.change(sw, { target: { value: "sw9" } });
    fireEvent.click(within(again).getByRole("button", { name: "Apply" }));
    expect(await within(again).findByText("unknown switch 'sw9'")).toBeTruthy();
    expect(sent).toHaveLength(2);
  });

  it("refetches when another tab changes a link", async () => {
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs/two-node-vlan/topology": { body: topology("deployed") },
      "GET /api/v1/labs/two-node-vlan/ports": { body: [] },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    await screen.findByTestId("port-c:eth1");
    const before = f.calls.filter((c) => c.includes("/topology")).length;
    act(() => FakeWebSocket.last().send({ seq: 1, ts: "t", topic: "link.changed", lab: "two-node-vlan",
      node: "c", data: { link: "c:eth1", patch: { state: "down" }, applied: true, changed: true } })); // prettier-ignore
    await waitFor(() => expect(f.calls.filter((c) => c.includes("/topology")).length).toBe(before + 1));
  });
});

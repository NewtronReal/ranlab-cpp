// The UI gates against a real ranlab-api (run by scripts/live-gate.sh, which sets
// RANLAB_API_URL; the API talks to scripts/fake-netd.py). Skipped otherwise.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { makeClient, unwrap } from "../src/api/client";
import { App } from "../src/App";

const api = process.env.RANLAB_API_URL;

describe.skipIf(!api)("against a real ranlab-api", () => {
  it("lists labs, and a new lab appears live over the WebSocket", async () => {
    const client = makeClient(api);
    const before = await unwrap(client.GET("/api/v1/labs"));
    expect(before.map((l) => l.name)).toContain("two-node-vlan");

    render(<App client={client} stream={{ url: api!.replace(/^http/, "ws") }} />);
    expect(await screen.findByRole("rowheader", { name: /two-node-vlan/ })).toBeTruthy();
    await screen.findByText("● live", {}, { timeout: 5000 });

    // A second lab, created behind the page's back: it must show up by itself.
    const lab = JSON.parse(readFileSync("../examples/labs/two-node-vlan.json", "utf8"));
    lab.name = "created-live";
    const r = await fetch(`${api}/api/v1/labs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(lab),
    });
    expect(r.status).toBe(201);
    await waitFor(() => expect(screen.getByRole("rowheader", { name: /created-live/ })).toBeTruthy(), {
      timeout: 5000,
    });
    cleanup();
  });

  // Phase 25 gate: the topology of two-node-vlan, live. The (fake) netd reports
  // the switch and ports present; its capture counters grow, the API's poller
  // turns them into port.stats events, and the page shows the rates.
  it("draws two-node-vlan's topology with live port rates", async () => {
    window.location.hash = "#/labs/two-node-vlan";
    render(<App client={makeClient(api)} stream={{ url: api!.replace(/^http/, "ws") }} />);
    for (const n of ["a", "b", "c"]) expect(await screen.findByTestId(`node-${n}`)).toBeTruthy();
    expect(screen.getByTestId("switch-sw0").textContent).toMatch(/rlbr-[0-9a-f]{8}/);
    const row = screen.getByTestId("port-c:eth1");
    expect(within(row).getByText("VLAN 200")).toBeTruthy();
    expect(within(row).getByText("up")).toBeTruthy();
    // The poller runs once a second; the fake grows 50 packets/s on access ports.
    // The first event is 0 pps (a rate needs two samples), so wait for a real one.
    const rate = () => Number(within(row).getByText(/pps/).textContent!.split(" ")[0]);
    await waitFor(() => expect(rate()).toBeGreaterThan(30), { timeout: 6000 });
    expect(rate()).toBeLessThan(70);
    expect(within(row).getByText(/^\d+ pps · \d+ kb\/s$/)).toBeTruthy();
    window.location.hash = "";
    cleanup();
  }, 15_000);

  // Phase 26 gate: a deployed dummy O-RU (real container, real SDK session).
  // Its stages, metric and logs stream in; the `sections` table inspector
  // renders and stays live: after the reset_carrier action (from the schema
  // form) the table shows the new carrier without a reload.
  it("shows a live node: stages, inspector table, action, metric, logs", async () => {
    const lab = process.env.RANLAB_GATE_LAB!;
    window.location.hash = `#/labs/${lab}/nodes/ru1`;
    render(<App client={makeClient(api)} stream={{ url: api!.replace(/^http/, "ws") }} />);
    await waitFor(() => expect(screen.getByText(/SDK python/)).toBeTruthy(), { timeout: 20_000 });

    const table = await screen.findByTestId("inspector-sections", {}, { timeout: 10_000 });
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(5), { timeout: 10_000 });
    const ccColumn = () => {
      const heads = within(table).getAllByRole("columnheader").map((h) => h.textContent);
      const i = heads.indexOf("cc");
      return within(table).getAllByRole("row").slice(1).map((r) => r.children[i]!.textContent);
    };
    expect(ccColumn()).toEqual(["0", "0", "0", "0"]);

    const form = screen.getByTestId("action-reset_carrier");
    fireEvent.change(within(form).getByLabelText(/cc/), { target: { value: "3" } });
    fireEvent.click(within(form).getByRole("button", { name: "Run" }));
    await waitFor(() => expect(within(form).getByText(/"resets": 1/)).toBeTruthy(), { timeout: 10_000 });
    await waitFor(() => expect(ccColumn()).toEqual(["3", "3", "3", "3"]), { timeout: 10_000 });
    const logs = screen.getByRole("list", { name: "logs" });
    await waitFor(() => expect(logs.textContent).toContain("carrier reset"), { timeout: 10_000 });

    // The O-RU walks its stages (1 s each), then reports a PTP offset every 5 s.
    await waitFor(
      () => expect(screen.getByTestId("metric-ptp_offset_ns{port=fh0}")).toBeTruthy(),
      { timeout: 40_000 },
    );
    const stages = within(screen.getByRole("list", { name: "stages" })).getAllByRole("listitem");
    expect(stages.length).toBeGreaterThan(1);
    expect(stages.every((li) => li.className.includes("ok"))).toBe(true);
    window.location.hash = "";
  }, 120_000);
});

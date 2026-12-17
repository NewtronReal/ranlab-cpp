// The UI gates against a real ranlab-api (run by scripts/live-gate.sh, which sets
// RANLAB_API_URL; the API talks to scripts/fake-netd.py). Skipped otherwise.
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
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
  }, 15_000);
});

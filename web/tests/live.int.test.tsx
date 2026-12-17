// The UI gates against a real ranlab-api (run by scripts/live-gate.sh, which sets
// RANLAB_API_URL; the API talks to scripts/fake-netd.py). Skipped otherwise.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
    cleanup();
  }, 120_000);

  // Phase 27 gate (README Phase 4): the demo lab, PTP GM + O-DU + O-RU, runs end
  // to end in the UI. The O-DU locks to the grandmaster only through the routed
  // announces; degrading the grandmaster from its page makes the O-DU lose lock
  // on its page. The traffic view shows each port's frames and decodes them.
  it("runs the PTP GM + O-DU + O-RU demo lab end to end in the UI", async () => {
    const lab = process.env.RANLAB_DEMO_LAB!;
    const go = async (hash: string) => {
      await act(async () => {
        window.location.hash = hash;
      });
    };
    const T = { timeout: 30_000 };
    await go("#/packages");
    render(<App client={makeClient(api)} stream={{ url: api!.replace(/^http/, "ws") }} />);

    // Packages: import through the page (identical bytes: a no-op), list, details.
    const bytes = readFileSync(process.env.RANLAB_GATE_PKG!);
    fireEvent.change(await screen.findByLabelText(/Import a package/), {
      target: { files: [new File([bytes], "ptp-gm-1.0.0.rlpkg", { type: "application/zip" })] },
    });
    expect(await screen.findByText("Imported ptp-gm@1.0.0.", {}, T)).toBeTruthy();
    for (const ref of ["dummy-odu@0.3.0", "dummy-oru@1.2.0", "ptp-gm@1.0.0"]) {
      expect(screen.getByRole("button", { name: ref })).toBeTruthy();
    }
    expect(within(screen.getByLabelText("package ptp-gm@1.0.0")).getByText("access 300")).toBeTruthy();

    // Topology: the three nodes on sw0.
    await go(`#/labs/${lab}`);
    for (const n of ["gm", "du1", "ru1"]) expect(await screen.findByTestId(`node-${n}`, {}, T)).toBeTruthy();

    // The O-DU locked to the grandmaster and brought the carrier up.
    await go(`#/labs/${lab}/nodes/du1`);
    const stage = (name: string) => screen.getByTestId(`stage-${name}`).className;
    await waitFor(() => expect(stage("cplane-active")).toContain("ok"), T);
    expect(stage("ptp-locked")).toContain("ok");
    const sync = await screen.findByTestId("inspector-sync", {}, T);
    await waitFor(() => expect(sync.textContent).toContain("grandmaster02:42:ac:ff:fe:00:00:01"), T);

    // Degrade the grandmaster from its page...
    await go(`#/labs/${lab}/nodes/gm`);
    const form = await screen.findByTestId("action-set_clock_class", {}, T);
    fireEvent.change(within(form).getByLabelText(/clockClass/), { target: { value: "248" } });
    fireEvent.click(within(form).getByRole("button", { name: "Run" }));
    await waitFor(() => expect(within(form).getByText(/"new": 248/)).toBeTruthy(), T);

    // ...and the O-DU loses lock, on its page.
    await go(`#/labs/${lab}/nodes/du1`);
    await waitFor(() => expect(stage("ptp-locked")).toContain("failed"), T);
    const logs = screen.getByRole("list", { name: "logs" });
    await waitFor(() => expect(logs.textContent).toContain("PTP lock lost"), T);

    // Recover, so the lab is left healthy.
    await go(`#/labs/${lab}/nodes/gm`);
    const again = await screen.findByTestId("action-set_clock_class", {}, T);
    fireEvent.change(within(again).getByLabelText(/clockClass/), { target: { value: "6" } });
    fireEvent.click(within(again).getByRole("button", { name: "Run" }));
    await go(`#/labs/${lab}/nodes/du1`);
    await waitFor(() => expect(stage("ptp-locked")).toContain("ok"), T);

    // Traffic: counters, the O-DU fronthaul's frames (PTP on 300, eCPRI on 100), a filter.
    await go(`#/labs/${lab}/traffic`);
    const row = await screen.findByTestId("traffic-du1:fh0", {}, T);
    await waitFor(() => expect(within(row).getByText(/100: [\d,]+ · 300: [1-9]/)).toBeTruthy(), T);
    fireEvent.click(within(row).getByRole("button", { name: "du1:fh0" }));
    const panel = await screen.findByTestId("port-packets", {}, T);
    await waitFor(() => expect(within(panel).getAllByText("eCPRI").length).toBeGreaterThan(0), T);
    expect(within(panel).getAllByText("PTP").length).toBeGreaterThan(0);
    fireEvent.change(within(panel).getByLabelText(/Display filter/), { target: { value: "ptp" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Decode" }));
    const decoded = await within(panel).findByTestId("decoded", {}, T);
    expect(decoded.textContent).toMatch(/[1-9]\d* of the newest \d+ frames match ptp/);
    expect(decoded.textContent).toContain("eth › vlan › ptp");
    await go("");
  }, 180_000);

  // Phase 28 gate: change a deployed link at runtime from the lab page. The API
  // applies it through netd (here the dry fake: it reports the port down and
  // stops its counters), stores it, and every open page refetches.
  it("edits a deployed link live: down with a new impairment, then back", async () => {
    const lab = process.env.RANLAB_DEMO_LAB!;
    const client = makeClient(api);
    const T = { timeout: 10_000 };
    const ruLink = async () =>
      (await unwrap(client.GET("/api/v1/labs/{lab}/topology", { params: { path: { lab } } }))).links.find(
        (l) => l.id === "ru1:fh0",
      )!;
    expect((await ruLink()).impairment).toEqual({ delayUs: 50, jitterUs: 5 }); // from fh-smoke.json

    window.location.hash = `#/labs/${lab}`;
    render(<App client={client} stream={{ url: api!.replace(/^http/, "ws") }} />);
    const row = await screen.findByTestId("port-ru1:fh0", {}, T);
    expect(within(row).getByText("+50 µs ±5 µs")).toBeTruthy();
    const edit = async (change: Record<string, string>, expected: string) => {
      fireEvent.click(within(row).getByRole("button", { name: "edit ru1:fh0" }));
      const form = screen.getByRole("form", { name: "edit ru1:fh0" });
      for (const [label, value] of Object.entries(change)) {
        fireEvent.change(within(form).getByLabelText(label), { target: { value } });
      }
      fireEvent.click(within(form).getByRole("button", { name: "Apply" }));
      await waitFor(() => expect(screen.getByRole("status").textContent).toBe(expected), T);
    };

    await edit({ State: "down", "Delay (µs)": "2000", "Jitter (µs)": "0", "Loss (%)": "1" },
               "ru1:fh0: the port changed"); // prettier-ignore
    await waitFor(() => expect(within(row).getByText("down (by the lab)")).toBeTruthy(), T);
    expect(within(row).getByText("+2 ms · 1% loss")).toBeTruthy();
    const now = await ruLink();
    expect([now.state, now.present, now.up]).toEqual(["down", true, false]); // netd's view
    // Down: the (fake) port carries nothing, so the poller reports 0 pps.
    await waitFor(() => expect(within(row).getByText(/^0 pps/)).toBeTruthy(), T);

    await edit({ State: "up", "Delay (µs)": "50", "Jitter (µs)": "5", "Loss (%)": "0" },
               "ru1:fh0: the port changed"); // prettier-ignore
    await waitFor(() => expect(within(row).getByText("+50 µs ±5 µs")).toBeTruthy(), T);
    const back = await ruLink();
    expect([back.state, back.up, back.impairment]).toEqual(["up", true, { delayUs: 50, jitterUs: 5 }]);
    await waitFor(() => expect(within(row).getByText(/^[1-9]\d* pps/)).toBeTruthy(), T);
    window.location.hash = "";
    cleanup();
  }, 60_000);
});

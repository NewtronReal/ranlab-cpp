// The Phase 24 gate against a real ranlab-api (run by scripts/live-gate.sh, which
// sets RANLAB_API_URL). Skipped in the normal test run.
import { render, screen, waitFor } from "@testing-library/react";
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
  });
});

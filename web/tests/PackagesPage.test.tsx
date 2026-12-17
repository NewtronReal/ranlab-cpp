import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { makeClient } from "../src/api/client";
import { App } from "../src/App";
import { asWebSocket, FakeWebSocket, fakeFetch } from "./fakes";

const pkg = (name: string, version: string, extra: Record<string, unknown> = {}) => ({
  name, version, ref: `${name}@${version}`, kind: "ptp", sha256: "ab".repeat(32),
  imported: "2026-12-17T10:00:00Z",
  manifest: { description: `${name} desc`, stages: ["boot", "gm-ready"],
              interfaces: [{ name: "ptp0", role: "ptp", mode: "access", vlan: 300 }],
              runtime: { command: ["/usr/bin/gm-sim"] }, sdk: { language: "python", required: true }, ...extra },
}); // prettier-ignore

describe("the packages page", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.location.hash = "#/packages";
  });
  afterEach(() => {
    window.location.hash = "";
  });

  it("lists packages, shows a manifest, and uploads the file as raw zip bytes", async () => {
    let stored = [pkg("dummy-oru", "1.2.0")];
    const uploads: string[] = [];
    const f = fakeFetch({
      "GET /api/v1/packages": () => ({ body: stored }),
      "POST /api/v1/packages": (_url, body) => {
        uploads.push(body);
        stored = [...stored, pkg("ptp-gm", "1.0.0")];
        return { status: 201, body: stored[1] };
      },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    expect(await screen.findByRole("button", { name: "dummy-oru@1.2.0" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Packages" }).getAttribute("aria-current")).toBe("page");

    const file = new File(["PK\u0003\u0004 pretend zip"], "ptp-gm-1.0.0.rlpkg", { type: "application/zip" });
    fireEvent.change(screen.getByLabelText(/Import a package/), { target: { files: [file] } });
    expect(await screen.findByText("Imported ptp-gm@1.0.0.")).toBeTruthy();
    expect(uploads).toEqual(["PK\u0003\u0004 pretend zip"]); // the bytes themselves, no multipart
    const detail = await screen.findByLabelText("package ptp-gm@1.0.0"); // the new one is selected
    expect(within(detail).getByText("boot → gm-ready")).toBeTruthy();
    expect(within(detail).getByText("access 300")).toBeTruthy();
    expect(within(detail).getByText("python (required)")).toBeTruthy();
    expect(await screen.findByRole("button", { name: "ptp-gm@1.0.0" })).toBeTruthy(); // list reloaded
  });

  it("shows every validation problem from a refused upload", async () => {
    const f = fakeFetch({
      "GET /api/v1/packages": { body: [] },
      "POST /api/v1/packages": {
        status: 422,
        body: { type: "about:blank", title: "Unprocessable Content", status: 422,
                detail: "the package has 2 problem(s)",
                problems: [{ path: "", message: "node.json: /kind: 'radio' is not one of [...]" },
                           { path: "", message: "../evil: path escapes the package" }] }, // prettier-ignore
      },
    });
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    expect(await screen.findByText(/No packages yet/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/Import a package/), { target: { files: [new File(["x"], "bad.rlpkg")] } });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("the package has 2 problem(s)");
    expect(within(alert).getAllByRole("listitem").map((li) => li.textContent?.trim())).toEqual([
      "node.json: /kind: 'radio' is not one of [...]",
      "../evil: path escapes the package",
    ]);
  });
});

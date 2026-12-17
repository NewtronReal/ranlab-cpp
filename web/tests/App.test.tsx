import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { makeClient } from "../src/api/client";
import { App } from "../src/App";
import { asWebSocket, FakeWebSocket, fakeFetch } from "./fakes";

const lab = (status: string, extra = {}) => ({
  name: "two-node-vlan",
  description: "Phase 1 acceptance lab",
  status,
  error: null,
  nodes: 3,
  links: 3,
  updated: "2026-12-17T10:00:00Z",
  ...extra,
});

function setup(routes: Parameters<typeof fakeFetch>[0]) {
  const f = fakeFetch(routes);
  render(
    <App
      client={makeClient("http://api.test", f.fetch)}
      stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }}
    />,
  );
  return f;
}

describe("the labs page", () => {
  beforeEach(() => FakeWebSocket.reset());

  it("lists labs from the API and follows lab.status events", async () => {
    let status = "defined";
    const f = setup({
      "GET /api/v1/events": { body: { events: [], last_seq: 41 } },
      "GET /api/v1/labs": () => ({ body: [lab(status)] }),
    });
    expect(await screen.findByRole("rowheader", { name: /two-node-vlan/ })).toBeTruthy();
    expect(screen.getByText("defined")).toBeTruthy();
    // The stream starts after the seq read *before* the list was fetched.
    expect(f.calls.slice(0, 2)).toEqual(["GET /api/v1/events?limit=1", "GET /api/v1/labs"]);
    const ws = FakeWebSocket.last();
    expect(ws.query().get("after")).toBe("41");
    expect(ws.query().getAll("topic")).toEqual(["lab.status"]);

    status = "deployed";
    act(() => {
      ws.send({ type: "live", last_seq: 41 });
      ws.send({ seq: 42, ts: "t", topic: "lab.status", lab: "two-node-vlan", node: null,
                data: { status: "deployed", error: null } }); // prettier-ignore
    });
    expect(await screen.findByText("deployed")).toBeTruthy();
    expect(screen.getByText("● live")).toBeTruthy();
  });

  it("shows the API's problem detail when the list fails", async () => {
    setup({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs": {
        status: 503,
        body: { type: "about:blank", title: "Unavailable", status: 503, detail: "database is locked" },
      },
    });
    expect((await screen.findByRole("alert")).textContent).toContain("database is locked");
  });

  it("says so when there are no labs", async () => {
    setup({
      "GET /api/v1/events": { body: { events: [], last_seq: 0 } },
      "GET /api/v1/labs": { body: [] },
    });
    expect(await screen.findByText(/No labs yet/)).toBeTruthy();
  });
});

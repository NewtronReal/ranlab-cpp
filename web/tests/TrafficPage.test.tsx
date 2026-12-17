import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { makeClient } from "../src/api/client";
import { App } from "../src/App";
import { PACKETS_MS } from "../src/views/TrafficPage";
import { asWebSocket, FakeWebSocket, fakeFetch } from "./fakes";
import { topology } from "./topology";

const count = (packets: number) => ({ packets, bytes: packets * 100 });
const stats = (node: string, packets: number, extra: Record<string, unknown> = {}) => ({
  lab: "two-node-vlan", node, iface: "eth1", name: `rl${node}`, running: true, error: "",
  packets, bytes: packets * 100, drops: 0, from_node: count(packets / 2), to_node: count(packets / 2),
  vlans: { "0": count(packets) }, ethertypes: { "0x0800": count(packets) }, pps: 0, bps: 0, drops_per_s: 0,
  ...extra,
}); // prettier-ignore
const pkt = (index: number, protocol: string, vlan?: number) => ({
  index, ts_ns: index * 1000, direction: index % 2 ? "to_node" : "from_node", length: 64, captured: 64,
  src: "02:00:00:00:00:01", dst: "01:1b:19:00:00:00", vlans: vlan ? [{ id: vlan, pcp: 0 }] : [],
  ethertype: "0x88f7", protocol, info: `${protocol} ${index}`,
}); // prettier-ignore

describe("the traffic page", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    window.location.hash = "#/labs/two-node-vlan/traffic";
  });
  afterEach(() => {
    window.location.hash = "";
    vi.useRealTimers();
  });

  it("shows counters live, a port's packets, a tshark filter, and the pcap link", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let ring = [pkt(0, "PTP", 300), pkt(1, "eCPRI", 100)];
    const decodeQueries: string[] = [];
    const f = fakeFetch({
      "GET /api/v1/events": { body: { events: [], last_seq: 3 } },
      "GET /api/v1/labs/two-node-vlan/topology": { body: topology("deployed") },
      "GET /api/v1/labs/two-node-vlan/ports": { body: [stats("a", 1000), stats("b", 10)] },
      "GET /api/v1/labs/two-node-vlan/nodes/a/ports/eth1/packets": () => ({ body: { total: ring.length, packets: ring } }),
      "GET /api/v1/labs/two-node-vlan/nodes/a/ports/eth1/decode": (url) => {
        decodeQueries.push(url.search);
        if (url.searchParams.get("filter") === "ptp.nope") {
          return { status: 422, body: { type: "about:blank", title: "Unprocessable Content", status: 422,
                                        detail: "invalid display filter: ptp.nope" } }; // prettier-ignore
        }
        // Layers out of order, as tshark gives them: the stack comes from frame.protocols.
        const layers = { vlan: {}, ptp: {}, frame: { frame_frame_protocols: "eth:ethertype:vlan:ethertype:ptp" }, eth: {} };
        return { body: { total: 2, frames: [{ index: 0, layers }] } };
      },
    }); // prettier-ignore
    render(<App client={makeClient("http://api.test", f.fetch)}
                stream={{ WebSocketImpl: asWebSocket, url: "ws://api.test" }} />); // prettier-ignore
    const rowA = await screen.findByTestId("traffic-a:eth1");
    expect(within(rowA).getByText("1,000")).toBeTruthy();
    expect(within(rowA).getByText("untagged: 1,000")).toBeTruthy();

    // A port.stats event updates the counters in place. (The socket opens in an
    // effect, which may run just after the row appeared: wait for it.)
    const ws = await waitFor(() => FakeWebSocket.last());
    act(() => ws.send({ seq: 4, ts: "t", topic: "port.stats", lab: "two-node-vlan", node: "a",
      data: stats("a", 1500, { pps: 50, bps: 40_000, drops: 2, drops_per_s: 1 }) })); // prettier-ignore
    expect(within(rowA).getByText("1,500")).toBeTruthy();
    expect(within(rowA).getByText("50 pps · 40 kb/s · 1 drops/s")).toBeTruthy();

    fireEvent.click(within(rowA).getByRole("button", { name: "a:eth1" }));
    const panel = await screen.findByTestId("port-packets");
    await waitFor(() => expect(within(panel).getByText("PTP 0")).toBeTruthy());
    expect(within(panel).getByText("300")).toBeTruthy(); // the VLAN column
    const link = within(panel).getByRole("link", { name: "Download pcapng" });
    expect(link.getAttribute("href")).toBe("/api/v1/labs/two-node-vlan/nodes/a/ports/eth1/pcap");

    // Live: the list follows the ring.
    ring = [...ring, pkt(2, "PTP", 300)];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PACKETS_MS + 50);
    });
    await waitFor(() => expect(within(panel).getByText("PTP 2")).toBeTruthy());

    // Decode with a display filter: on demand, and errors are shown, not thrown.
    fireEvent.change(within(panel).getByLabelText(/Display filter/), { target: { value: " ptp " } });
    fireEvent.click(within(panel).getByRole("button", { name: "Decode" }));
    const decoded = await within(panel).findByTestId("decoded");
    expect(decoded.textContent).toContain("1 of the newest 2 frames match ptp");
    expect(decoded.textContent).toContain("#0 eth › vlan › ptp");
    expect(new URLSearchParams(decodeQueries[0]).get("filter")).toBe("ptp"); // trimmed
    fireEvent.change(within(panel).getByLabelText(/Display filter/), { target: { value: "ptp.nope" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Decode" }));
    expect((await within(panel).findByRole("alert")).textContent).toContain("invalid display filter");
    expect(decodeQueries).toHaveLength(2); // never on a timer
  });
});

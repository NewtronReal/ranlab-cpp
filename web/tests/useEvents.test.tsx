import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ApiEvent } from "../src/api/client";
import { useEvents, type EventOptions } from "../src/hooks/useEvents";
import { asWebSocket, FakeWebSocket } from "./fakes";

function Probe(props: Omit<EventOptions, "WebSocketImpl" | "url">) {
  const { status } = useEvents({ ...props, WebSocketImpl: asWebSocket, url: "ws://api.test" });
  return <span data-testid="status">{status}</span>;
}

const ev = (seq: number): ApiEvent =>
  ({ seq, ts: "t", topic: "lab.status", lab: "x", node: null, data: {} }) as ApiEvent;

describe("useEvents", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it("waits until it knows where to start", () => {
    render(<Probe after={null} onEvent={() => {}} />);
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("connects after the given seq, with the filters", () => {
    render(<Probe after={41} lab="lab1" topics={["lab.status", "node.stage"]} onEvent={() => {}} />);
    const q = FakeWebSocket.last().query();
    expect(q.get("after")).toBe("41");
    expect(q.get("lab")).toBe("lab1");
    expect(q.getAll("topic")).toEqual(["lab.status", "node.stage"]);
  });

  it("drops repeats (at-least-once delivery) and reports status", () => {
    const seen: number[] = [];
    const { getByTestId } = render(<Probe after={5} onEvent={(e) => seen.push(e.seq)} />);
    const ws = FakeWebSocket.last();
    expect(getByTestId("status").textContent).toBe("replaying");
    act(() => {
      for (const s of [6, 6, 5, 7]) ws.send(ev(s));
      ws.send({ type: "live", last_seq: 7 });
    });
    expect(seen).toEqual([6, 7]);
    expect(getByTestId("status").textContent).toBe("live");
  });

  it("reconnects after the last seq it saw, with growing backoff", () => {
    const seen: number[] = [];
    render(<Probe after={0} onEvent={(e) => seen.push(e.seq)} />);
    act(() => FakeWebSocket.last().send(ev(3)));
    act(() => FakeWebSocket.last().drop(1013)); // "too slow, try again later"
    act(() => vi.advanceTimersByTime(499));
    expect(FakeWebSocket.instances).toHaveLength(1);
    act(() => vi.advanceTimersByTime(1));
    expect(FakeWebSocket.instances).toHaveLength(2);
    expect(FakeWebSocket.last().query().get("after")).toBe("3"); // resume, don't restart
    act(() => FakeWebSocket.last().send(ev(3))); // the replay repeats it
    act(() => FakeWebSocket.last().send(ev(4)));
    expect(seen).toEqual([3, 4]);
    act(() => FakeWebSocket.last().drop());
    act(() => vi.advanceTimersByTime(999)); // second attempt waits twice as long
    expect(FakeWebSocket.instances).toHaveLength(2);
    act(() => vi.advanceTimersByTime(1));
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it("reports gaps and stops cleanly on unmount", () => {
    const gaps: number[][] = [];
    const { unmount } = render(
      <Probe after={10} onEvent={() => {}} onGap={(a, o) => gaps.push([a, o])} />,
    );
    act(() => FakeWebSocket.last().send({ type: "gap", after: 10, oldest: 500 }));
    expect(gaps).toEqual([[10, 500]]);
    const ws = FakeWebSocket.last();
    unmount();
    expect(ws.closed).toBe(true);
    act(() => vi.advanceTimersByTime(60_000));
    expect(FakeWebSocket.instances).toHaveLength(1); // no reconnect after unmount
  });
});

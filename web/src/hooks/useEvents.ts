// The live event stream (GET /api/v1/ws), as a React hook.
//
// The server's rules (api/stream.py) and what this hook does about each:
// * Resume by seq: connect with ?after=<last seq seen>. The hook remembers the
//   last seq across reconnects, so nothing is lost when the connection drops.
// * At-least-once: a reconnect may repeat events, so anything with seq <= last
//   is dropped here (dedupe by seq).
// * {"type":"gap"}: events were trimmed before we saw them. Reported through
//   onGap, so a view can reload its state from the REST API.
// * {"type":"live"}: the replay is done; status becomes "live".
// * Close code 1013 ("try again later"): we were too slow. Reconnect, like any
//   other drop, with backoff (0.5 s, doubling, at most 10 s).
import { useEffect, useRef, useState } from "react";

import type { ApiEvent } from "../api/client";

export type StreamStatus = "connecting" | "replaying" | "live" | "closed";

export interface EventOptions {
  lab?: string;
  node?: string;
  topics?: string[];
  // Stream events with seq > after. null: not yet (no connection until the
  // caller knows where to start; see useLabs for why that order matters).
  after: number | null;
  onEvent: (e: ApiEvent) => void;
  onGap?: (after: number, oldest: number) => void;
  // Injected in tests; the browser's WebSocket otherwise.
  WebSocketImpl?: typeof WebSocket;
  url?: string; // where /api/v1/ws is; derived from the page's location by default
}

export const MAX_BACKOFF_MS = 10_000;

export function wsUrl(
  base: string,
  after: number,
  lab?: string,
  topics: string[] = [],
  node?: string,
) {
  const u = new URL("/api/v1/ws", base);
  u.searchParams.set("after", String(after));
  if (lab) u.searchParams.set("lab", lab);
  if (node) u.searchParams.set("node", node);
  for (const t of topics) u.searchParams.append("topic", t);
  return u.toString();
}

function pageBase(): string {
  const { protocol, host } = window.location;
  return `${protocol === "https:" ? "wss:" : "ws:"}//${host}`;
}

export function useEvents(opts: EventOptions): { status: StreamStatus; lastSeq: number } {
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const [lastSeq, setLastSeq] = useState(opts.after ?? 0);
  // The callbacks may change every render; the connection must not.
  const handlers = useRef(opts);
  handlers.current = opts;
  const topicsKey = (opts.topics ?? []).join(",");
  const ready = opts.after !== null;

  useEffect(() => {
    if (opts.after === null) return; // not ready: no connection yet
    const WS = opts.WebSocketImpl ?? WebSocket;
    let last = opts.after;
    let socket: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let backoff = 500;
    let stopped = false;

    const connect = () => {
      setStatus("replaying");
      socket = new WS(wsUrl(opts.url ?? pageBase(), last, opts.lab, opts.topics, opts.node));
      socket.onmessage = (msg: MessageEvent) => {
        const m = JSON.parse(String(msg.data));
        if (m.type === "live") {
          backoff = 500; // a healthy connection resets the backoff
          setStatus("live");
        } else if (m.type === "gap") {
          handlers.current.onGap?.(m.after, m.oldest);
        } else if (typeof m.seq === "number" && m.seq > last) {
          last = m.seq;
          setLastSeq(last);
          handlers.current.onEvent(m as ApiEvent);
        }
      };
      socket.onclose = () => {
        if (stopped) return;
        setStatus("connecting");
        timer = setTimeout(connect, backoff);
        backoff = Math.min(backoff * 2, MAX_BACKOFF_MS);
      };
    };
    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      socket?.close();
      setStatus("closed");
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reconnect only when the filter changes
  }, [ready, opts.lab, opts.node, topicsKey, opts.url, opts.WebSocketImpl]);

  return { status, lastSeq };
}

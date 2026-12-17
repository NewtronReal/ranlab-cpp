// The lab list: fetched over REST, refreshed when a lab.status event arrives.
// The API stays the source of truth: an event only says "something changed",
// and the list is fetched again rather than patched by hand in the browser.
//
// Order matters, or a change can slip through unseen:
//   1. read the newest seq (GET /api/v1/events),
//   2. fetch the list,
//   3. stream events after that seq.
// A change between 1 and 2 is in the list *and* arrives as an event (one extra,
// harmless reload). Fetching the list first and then streaming "from now" would
// miss a change made between the two.
import { useCallback, useEffect, useRef, useState } from "react";

import { type Client, type LabSummary, unwrap } from "../api/client";
import { useEvents, type EventOptions, type StreamStatus } from "./useEvents";

export interface LabsState {
  labs: LabSummary[] | null; // null until the first fetch returns
  error: string | null;
  stream: StreamStatus;
  reload: () => void;
}

export function useLabs(
  client: Client,
  stream: Pick<EventOptions, "WebSocketImpl" | "url"> = {},
): LabsState {
  const [labs, setLabs] = useState<LabSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0); // ignore answers to requests that were superseded

  const reload = useCallback(() => {
    const mine = ++generation.current;
    unwrap(client.GET("/api/v1/labs"))
      .then((data) => {
        if (mine !== generation.current) return;
        setLabs(data);
        setError(null);
      })
      .catch((e: unknown) => {
        if (mine !== generation.current) return;
        setError(e instanceof Error ? e.message : String(e));
      });
  }, [client]);

  const [start, setStart] = useState<number | null>(null);
  useEffect(() => {
    setStart(null);
    unwrap(client.GET("/api/v1/events", { params: { query: { limit: 1 } } }))
      .then((page) => {
        setStart(page.last_seq); // 1.
        reload(); // 2.
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [client, reload]);
  const { status } = useEvents({
    ...stream,
    after: start, // 3.
    topics: ["lab.status"],
    onEvent: reload,
    onGap: reload,
  });
  return { labs, error, stream: status, reload };
}

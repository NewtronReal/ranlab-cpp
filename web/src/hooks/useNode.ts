// One node's live view. History and position come from a single request:
// GET /events?lab&node&newest=true returns the node's recent events *and* the
// log's last_seq, read before the query (so resuming from it misses nothing).
// The reducer drops repeats by seq. The catalog (inspectors, actions, APIs) is
// fetched again whenever the reducer says the registry changed.
import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { type ApiEvent, type Client, type Schemas, unwrap } from "../api/client";
import { initial, type NodeState, reduce, TOPICS } from "../node/state";
import { useEvents, type EventOptions, type StreamStatus } from "./useEvents";

export type CatalogEntry = Schemas["CatalogEntry"];
export const HISTORY = 1000;

type Action = { type: "events"; events: ApiEvent[] } | { type: "reset" };

function reducer(s: NodeState, a: Action): NodeState {
  return a.type === "reset" ? initial : a.events.reduce(reduce, s);
}

export interface NodeView {
  state: NodeState;
  catalog: CatalogEntry[];
  error: string | null;
  stream: StreamStatus;
  invoke: (kind: "inspector" | "action", name: string, args?: Record<string, unknown>) => Promise<unknown>;
}

export function useNode(
  client: Client,
  lab: string,
  node: string,
  stream: Pick<EventOptions, "WebSocketImpl" | "url"> = {},
): NodeView {
  const [state, dispatch] = useReducer(reducer, initial);
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [start, setStart] = useState<number | null>(null);
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));

  useEffect(() => {
    let live = true;
    dispatch({ type: "reset" });
    setStart(null);
    const query = { lab, node, topic: TOPICS, limit: HISTORY, newest: true };
    unwrap(client.GET("/api/v1/events", { params: { query } }))
      .then((page) => {
        if (!live) return;
        dispatch({ type: "events", events: page.events });
        setStart(page.last_seq);
      })
      .catch((e: unknown) => live && fail(e));
    return () => {
      live = false;
    };
  }, [client, lab, node]);

  const generation = useRef(0);
  useEffect(() => {
    const mine = ++generation.current;
    const path = { params: { path: { lab, node } } };
    unwrap(client.GET("/api/v1/labs/{lab}/nodes/{node}/apis", path))
      .then((c) => mine === generation.current && setCatalog(c))
      .catch((e: unknown) => mine === generation.current && fail(e));
  }, [client, lab, node, state.registry]);

  const { status } = useEvents({
    ...stream,
    after: start,
    lab,
    node,
    topics: TOPICS,
    onEvent: (e) => dispatch({ type: "events", events: [e] }),
    // Events were trimmed while we were away: start again from fresh history.
    onGap: () => setError("missed events (history was trimmed); reload the page"),
  });

  const invoke = useCallback(
    async (kind: "inspector" | "action", name: string, args: Record<string, unknown> = {}) => {
      const r = await unwrap(
        client.POST("/api/v1/labs/{lab}/nodes/{node}/invoke", {
          params: { path: { lab, node } },
          body: { kind, name, args, timeout: 10 },
        }),
      );
      return r.result;
    },
    [client, lab, node],
  );

  return { state, catalog, error, stream: status, invoke };
}

// One lab's live view: topology plus per-port rates.
// Same order as useLabs (newest seq → REST → stream from that seq), so nothing
// is missed. lab.status and node.agent events make the topology refetch;
// port.stats events carry the rates themselves and update them in place.
import { useCallback, useEffect, useRef, useState } from "react";

import { type ApiEvent, type Client, type Schemas, unwrap } from "../api/client";
import { portKey, type Topology } from "../topology/graph";
import { useEvents, type EventOptions, type StreamStatus } from "./useEvents";

export type PortStats = Schemas["PortStats"];

export interface LabState {
  topology: Topology | null;
  // The whole PortStats per port (rates and counters): port.stats events carry it.
  rates: Record<string, PortStats>;
  error: string | null;
  stream: StreamStatus;
  reload: () => void;
}

// link.changed: someone (maybe another tab) edited a link.
const REFETCH_ON = new Set(["lab.status", "node.agent", "link.changed"]);

export function useLab(
  client: Client,
  lab: string,
  stream: Pick<EventOptions, "WebSocketImpl" | "url"> = {},
): LabState {
  const [topology, setTopology] = useState<Topology | null>(null);
  const [rates, setRates] = useState<Record<string, PortStats>>({});
  const [error, setError] = useState<string | null>(null);
  const [start, setStart] = useState<number | null>(null);
  const generation = useRef(0);

  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
  const reload = useCallback(() => {
    const mine = ++generation.current;
    const path = { params: { path: { lab } } };
    Promise.all([
      unwrap(client.GET("/api/v1/labs/{lab}/topology", path)),
      unwrap(client.GET("/api/v1/labs/{lab}/ports", path)),
    ])
      .then(([topo, ports]) => {
        if (mine !== generation.current) return;
        setTopology(topo);
        setRates(Object.fromEntries(ports.map((p) => [portKey(p.node, p.iface), p])));
        setError(null);
      })
      .catch((e: unknown) => mine === generation.current && fail(e));
  }, [client, lab]);

  useEffect(() => {
    setStart(null);
    setTopology(null);
    unwrap(client.GET("/api/v1/events", { params: { query: { limit: 1 } } }))
      .then((page) => {
        setStart(page.last_seq);
        reload();
      })
      .catch(fail);
  }, [client, reload]);

  const onEvent = (e: ApiEvent) => {
    if (e.topic === "port.stats" && e.node) {
      const d = e.data as unknown as PortStats;
      setRates((r) => ({ ...r, [portKey(e.node as string, d.iface)]: d }));
    } else if (REFETCH_ON.has(e.topic)) {
      reload();
    }
  };
  const { status } = useEvents({
    ...stream,
    after: start,
    lab,
    topics: ["lab.status", "node.agent", "link.changed", "port.stats"],
    onEvent,
    onGap: reload,
  });
  return { topology, rates, error, stream: status, reload };
}

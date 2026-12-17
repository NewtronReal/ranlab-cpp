import { useCallback, useEffect, useRef, useState } from "react";

import { type Client, type Schemas, unwrap } from "../api/client";
import type { EventOptions } from "../hooks/useEvents";
import { type PortStats, useLab } from "../hooks/useLab";
import { formatRate, portKey, vlanLabel } from "../topology/graph";

type Packet = Schemas["PacketSummary"];
type Decoded = Schemas["DecodedFrame"];
export const PACKETS_MS = 2000;

const n = (v: number) => v.toLocaleString();

// The protocol stack of a decoded frame, outermost first. tshark's JSON doesn't
// keep its layers in order, but frame.protocols does ("eth:ethertype:vlan:...").
export function stack(f: Decoded): string {
  const frame = f.layers.frame as Record<string, unknown> | undefined;
  const p = frame?.frame_frame_protocols;
  const names = typeof p === "string" ? p.split(":") : Object.keys(f.layers).filter((k) => k !== "frame");
  return names.filter((x) => x !== "ethertype").join(" › ");
}

export function TrafficPage({ client, lab, stream }: {
  client: Client; lab: string; stream?: Pick<EventOptions, "WebSocketImpl" | "url">;
}) { // prettier-ignore
  const { topology, rates, error } = useLab(client, lab, stream);
  const [port, setPort] = useState<{ node: string; iface: string } | null>(null);
  return (
    <section>
      <p>
        <a href="#/">Labs</a> / <a href={`#/labs/${encodeURIComponent(lab)}`}>{lab}</a> / traffic
      </p>
      <h2>Traffic</h2>
      {error ? <p role="alert" className="error">{error}</p> : null}
      {topology ? (
        <table className="labs ports">
          <thead>
            <tr>
              <th scope="col">Port</th>
              <th scope="col">VLANs</th>
              <th scope="col">Packets</th>
              <th scope="col">Bytes</th>
              <th scope="col">Drops</th>
              <th scope="col">Now</th>
              <th scope="col">By VLAN</th>
            </tr>
          </thead>
          <tbody>
            {topology.links.map((l) => {
              const s: PortStats | undefined = rates[portKey(l.node, l.iface)];
              const chosen = port?.node === l.node && port.iface === l.iface;
              return (
                <tr key={l.id} data-testid={`traffic-${l.node}:${l.iface}`} className={chosen ? "selected" : ""}>
                  <th scope="row">
                    <button type="button" className="link" onClick={() => setPort({ node: l.node, iface: l.iface })}>
                      {l.node}:{l.iface}
                    </button>
                  </th>
                  <td>{vlanLabel(l)}</td>
                  <td>{s ? n(s.packets) : "—"}</td>
                  <td>{s ? n(s.bytes) : "—"}</td>
                  <td>{s ? n(s.drops) : "—"}</td>
                  <td>{formatRate(s) || "—"}</td>
                  <td className="small">
                    {s ? Object.entries(s.vlans).map(([v, c]) => `${v === "0" ? "untagged" : v}: ${n(c.packets)}`).join(" · ") : ""}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : (
        <p className="muted">Loading…</p>
      )}
      {port ? <PortPackets key={`${port.node}:${port.iface}`} client={client} lab={lab} {...port} /> : (
        <p className="muted">Choose a port to see its packets.</p>
      )}
    </section>
  ); // prettier-ignore
}

export function PortPackets({ client, lab, node, iface }: {
  client: Client; lab: string; node: string; iface: string;
}) { // prettier-ignore
  const path = { lab, node, iface };
  const [packets, setPackets] = useState<{ total: number; list: Packet[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState(true);
  const [filter, setFilter] = useState("");
  const [decoded, setDecoded] = useState<{ filter: string; total: number; frames: Decoded[] } | null>(null);
  const [decodeError, setDecodeError] = useState<string | null>(null);
  const busy = useRef(false);

  const load = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const r = await unwrap(
        client.GET("/api/v1/labs/{lab}/nodes/{node}/ports/{iface}/packets", {
          params: { path: { lab, node, iface }, query: { limit: 50 } },
        }),
      );
      setPackets({ total: r.total, list: r.packets });
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      busy.current = false;
    }
  }, [client, lab, node, iface]);

  useEffect(() => {
    void load();
    if (!live) return;
    const t = setInterval(() => void load(), PACKETS_MS);
    return () => clearInterval(t);
  }, [load, live]);

  // Decoding runs tshark on the server, so it happens when asked, not on a
  // timer; the API refuses (429) past a couple at once.
  const decode = async () => {
    setDecodeError(null);
    try {
      const query = { last: 200, ...(filter.trim() ? { filter: filter.trim() } : {}) };
      const r = await unwrap(
        client.GET("/api/v1/labs/{lab}/nodes/{node}/ports/{iface}/decode", { params: { path, query } }),
      );
      setDecoded({ filter: filter.trim(), total: r.total, frames: r.frames });
    } catch (e) {
      setDecoded(null);
      setDecodeError(e instanceof Error ? e.message : String(e));
    }
  };

  const href = `/api/v1/labs/${encodeURIComponent(lab)}/nodes/${encodeURIComponent(node)}/ports/${encodeURIComponent(iface)}/pcap`;
  return (
    <div className="panel" data-testid="port-packets">
      <header>
        <strong>{node}:{iface}</strong>
        {packets ? <span className="muted small">{n(packets.total)} frames in the ring</span> : null}
        <label className="small">
          <input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} /> live
        </label>
        <a href={href} download={`${lab}-${node}-${iface}.pcapng`}>Download pcapng</a>
      </header>
      {error ? <p role="alert" className="error">{error}</p> : null}
      <form
        className="filter"
        onSubmit={(e) => {
          e.preventDefault();
          void decode();
        }}
      >
        <label className="field">
          Display filter (tshark)
          <input name="filter" placeholder="ptp || ecpri" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </label>
        <button type="submit">Decode</button>
      </form>
      {decodeError ? <p role="alert" className="error">{decodeError}</p> : null}
      {decoded ? (
        <div data-testid="decoded">
          <p className="small">
            {decoded.frames.length} of the newest {Math.min(200, decoded.total)} frames match
            {decoded.filter ? <> <code>{decoded.filter}</code></> : null}.
          </p>
          <ol className="log">
            {decoded.frames.slice(0, 100).map((f) => (
              <li key={f.index}>
                #{f.index} {stack(f)}
              </li>
            ))}
          </ol>
        </div>
      ) : null}
      {packets ? (
        <table className="labs packets">
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">Dir</th>
              <th scope="col">VLAN</th>
              <th scope="col">Protocol</th>
              <th scope="col">Length</th>
              <th scope="col">Info</th>
            </tr>
          </thead>
          <tbody>
            {packets.list.map((p) => (
              <tr key={p.index}>
                <td>{p.index}</td>
                <td>{p.direction === "from_node" ? "→" : p.direction === "to_node" ? "←" : ""}</td>
                <td>{p.vlans.map((v) => v.id).join(".") || "—"}</td>
                <td>{p.protocol}</td>
                <td>{p.length}</td>
                <td className="small">{p.info}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  ); // prettier-ignore
}

import { useState } from "react";

import type { Client } from "../api/client";
import type { EventOptions } from "../hooks/useEvents";
import { useLab } from "../hooks/useLab";
import {
  formatRate,
  portKey,
  presentHealth,
  vlanLabel,
  type PortRate,
  type Topology,
} from "../topology/graph";
import { impairmentLabel } from "../topology/linkPatch";
import { TopologyView } from "../topology/TopologyView";
import { LinkEditor } from "./LinkEditor";
import { StatusBadge } from "./LabsView";

export function LabPage({
  client,
  lab,
  stream,
}: {
  client: Client;
  lab: string;
  stream?: Pick<EventOptions, "WebSocketImpl" | "url">;
}) {
  const { topology, rates, error, reload } = useLab(client, lab, stream);
  const [editing, setEditing] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const link = topology?.links.find((l) => l.id === editing);
  return (
    <section className="lab-page">
      <p>
        <a href="#/">← Labs</a> · <a href={`#/labs/${encodeURIComponent(lab)}/traffic`}>Traffic</a>
      </p>
      <h2>
        {lab} {topology ? <StatusBadge status={topology.status} /> : null}
      </h2>
      {error ? <p role="alert" className="error">{error}</p> : null}
      {topology?.error ? <p className="error">{topology.error}</p> : null}
      {topology && topology.warnings.length > 0 ? (
        <ul className="warnings" aria-label="warnings">
          {topology.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      ) : null}
      {topology ? (
        <>
          <TopologyView topology={topology} rates={rates} />
          <PortsTable topology={topology} rates={rates} onEdit={setEditing} />
          {notice ? <p role="status" className="muted">{notice}</p> : null}
          {link ? (
            <LinkEditor
              key={link.id}
              client={client}
              lab={lab}
              link={link}
              switches={topology.switches.map((s) => s.name)}
              onDone={(message) => {
                setEditing(null);
                setNotice(message);
                if (message) reload();
              }}
            />
          ) : null}
        </>
      ) : (
        <p className="muted">Loading…</p>
      )}
    </section>
  );
}

function linkState(topo: Topology, l: Topology["links"][number]): string {
  if (l.state === "down") return "down (by the lab)";
  if (l.present) return l.up ? "up" : "down";
  return presentHealth(topo.status, false) === "bad" ? "missing" : "not created";
}

export function PortsTable({
  topology,
  rates,
  onEdit,
}: {
  topology: Topology;
  rates: Record<string, PortRate>;
  onEdit?: (link: string) => void;
}) {
  return (
    <table className="labs ports">
      <caption>Ports</caption>
      <thead>
        <tr>
          <th scope="col">Link</th>
          <th scope="col">Port</th>
          <th scope="col">Switch</th>
          <th scope="col">VLANs</th>
          <th scope="col">State</th>
          <th scope="col">Impairment</th>
          <th scope="col">Traffic</th>
          {onEdit ? <th scope="col"><span className="sr-only">Edit</span></th> : null}
        </tr>
      </thead>
      <tbody>
        {topology.links.map((l) => (
          <tr key={l.id} data-testid={`port-${l.node}:${l.iface}`}>
            <th scope="row">{l.id}</th>
            <td>
              {l.node}:{l.iface}
              {l.port ? <div className="small muted">{l.port}</div> : null}
            </td>
            <td>{l.switch}</td>
            <td>{vlanLabel(l)}</td>
            <td>{linkState(topology, l)}</td>
            <td>{impairmentLabel(l.impairment) || "—"}</td>
            <td>{formatRate(rates[portKey(l.node, l.iface)]) || "—"}</td>
            {onEdit ? (
              <td>
                <button type="button" onClick={() => onEdit(l.id)} aria-label={`edit ${l.id}`}>
                  Edit
                </button>
              </td>
            ) : null}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

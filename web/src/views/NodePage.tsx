import { useEffect, useRef, useState } from "react";

import type { Client } from "../api/client";
import type { EventOptions } from "../hooks/useEvents";
import { type CatalogEntry, useNode } from "../hooks/useNode";
import { renderResult, Sparkline } from "../node/render";
import { argsFrom, fieldsFor } from "../node/schemaForm";
import { atLeast, durationMs, LEVELS, type NodeState } from "../node/state";

type Invoke = ReturnType<typeof useNode>["invoke"];
export const REFRESH_MS = 2000;

export function NodePage({ client, lab, node, stream }: {
  client: Client; lab: string; node: string;
  stream?: Pick<EventOptions, "WebSocketImpl" | "url">;
}) { // prettier-ignore
  const { state, catalog, error, stream: live, invoke } = useNode(client, lab, node, stream);
  const inspectors = catalog.filter((c) => c.kind === "inspector");
  const actions = catalog.filter((c) => c.kind === "action");
  const apis = catalog.filter((c) => c.kind === "api");
  return (
    <section className="node-page">
      <p>
        <a href="#/">Labs</a> / <a href={`#/labs/${encodeURIComponent(lab)}`}>{lab}</a>
      </p>
      <h2>
        {node} <AgentBadge state={state} />
        <span className={`stream ${live}`}>{live === "live" ? "● live" : `○ ${live}`}</span>
      </h2>
      {error ? <p role="alert" className="error">{error}</p> : null}
      <div className="node-grid">
        <Stages state={state} />
        <Metrics state={state} />
      </div>
      <h3>Inspectors</h3>
      {inspectors.length === 0 ? <p className="muted">None registered.</p> : null}
      {inspectors.map((c) => (
        <InspectorPanel key={c.name} entry={c} invoke={invoke} registry={state.registry} />
      ))}
      <h3>Actions</h3>
      {actions.length === 0 ? <p className="muted">None registered.</p> : null}
      {actions.map((c) => (
        <ActionPanel key={c.name} entry={c} invoke={invoke} />
      ))}
      {apis.length > 0 ? <Apis apis={apis} /> : null}
      <Logs state={state} />
    </section>
  );
}

function AgentBadge({ state }: { state: NodeState }) {
  const a = state.agent;
  const text =
    a.state === "connected" ? `SDK ${a.sdk ?? ""} ${a.version ?? ""}`.trim()
    : a.state === "disconnected" ? `SDK disconnected${a.reason ? ` (${a.reason})` : ""}`
    : "no SDK session seen"; // prettier-ignore
  return (
    <span className={`badge ${a.state === "connected" ? "deployed" : "defined"}`} title={`container: ${state.container}`}>
      {text}
      {a.drops > 0 ? ` · ${a.drops} dropped` : ""}
    </span>
  ); // prettier-ignore
}

function useNow(ms: number) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

export function Stages({ state }: { state: NodeState }) {
  const now = useNow(1000);
  const durations = state.stages.map((s) => durationMs(s, now) ?? 0);
  const longest = Math.max(1, ...durations);
  return (
    <div className="panel">
      <h3>Stages</h3>
      {state.stages.length === 0 ? <p className="muted">No stages reported.</p> : null}
      <ol className="stages" aria-label="stages">
        {state.stages.map((s, i) => (
          <li key={s.name} className={`stage ${s.status}`} data-testid={`stage-${s.name}`}>
            <span className="stage-name">{s.name}</span>
            <span className="stage-bar" style={{ width: `${(durations[i]! / longest) * 100}%` }} />
            <span className="stage-status">
              {s.status}
              {s.started ? ` · ${(durations[i]! / 1000).toFixed(1)} s` : ""}
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

export function Metrics({ state }: { state: NodeState }) {
  const series = Object.values(state.metrics).sort((a, b) => a.key.localeCompare(b.key));
  return (
    <div className="panel">
      <h3>Metrics</h3>
      {series.length === 0 ? <p className="muted">No metrics reported.</p> : null}
      <table className="labs metrics">
        <tbody>
          {series.map((s) => (
            <tr key={s.key} data-testid={`metric-${s.key}`}>
              <th scope="row">{s.key}</th>
              <td>{s.points.at(-1)?.value}</td>
              <td>
                <Sparkline values={s.points.map((p) => p.value)} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Polls one inspector while "live" is on. Inspectors are pull-only (the node
// computes the answer when asked), so "live" means: ask again every 2 s.
export function InspectorPanel({ entry, invoke, registry }: {
  entry: CatalogEntry; invoke: Invoke; registry: number;
}) { // prettier-ignore
  const [result, setResult] = useState<{ value: unknown } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [auto, setAuto] = useState(true);
  const history = useRef<number[]>([]);
  const busy = useRef(false);

  const refresh = async () => {
    if (busy.current) return; // never stack calls on a slow node
    busy.current = true;
    try {
      const value = await invoke("inspector", entry.name);
      if (typeof value === "number") history.current = [...history.current, value].slice(-60);
      setResult({ value });
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      busy.current = false;
    }
  };
  useEffect(() => {
    void refresh();
    if (!auto) return;
    const t = setInterval(() => void refresh(), REFRESH_MS);
    return () => clearInterval(t);
    // `refresh` is left out on purpose: it is a new function every render, and
    // listing it would restart the timer on every render.
  }, [auto, entry.name, registry]);

  return (
    <div className="panel inspector" data-testid={`inspector-${entry.name}`}>
      <header>
        <strong>{entry.name}</strong> <span className="muted small">{entry.ui ?? "json"}</span>
        {entry.description ? <span className="muted small"> · {entry.description}</span> : null}
        <label className="small">
          <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} /> live
        </label>
        <button type="button" onClick={() => void refresh()}>Refresh</button>
      </header>
      {error ? <p role="alert" className="error">{error}</p> : null}
      {result
        ? renderResult(entry.ui, result.value, { schema: entry.outputSchema, history: history.current.slice(0, -1) })
        : <p className="muted">Loading…</p>}
    </div>
  ); // prettier-ignore
}

export function ActionPanel({ entry, invoke }: { entry: CatalogEntry; invoke: Invoke }) {
  const fields = fieldsFor(entry.inputSchema);
  const [values, setValues] = useState<Record<string, string>>({});
  const [raw, setRaw] = useState("{}");
  const [out, setOut] = useState<{ ok: boolean; value: unknown } | null>(null);
  const run = async () => {
    try {
      const args = fields ? argsFrom(fields, values) : (JSON.parse(raw) as Record<string, unknown>);
      setOut({ ok: true, value: await invoke("action", entry.name, args) });
    } catch (e) {
      setOut({ ok: false, value: e instanceof Error ? e.message : String(e) });
    }
  };
  return (
    <form
      // One validator, ours (argsFrom): the browser's own (min/max) would block
      // the submit with a different message, and couldn't check JSON args anyway.
      noValidate
      className="panel action"
      data-testid={`action-${entry.name}`}
      onSubmit={(e) => {
        e.preventDefault();
        void run();
      }}
    >
      <header>
        <strong>{entry.name}</strong>
        {entry.description ? <span className="muted small"> · {entry.description}</span> : null}
      </header>
      {fields ? (
        fields.map((f) => (
          <label key={f.name} className="field">
            {f.name}
            {f.required ? " *" : ""}
            <input
              name={f.name}
              type={f.type === "integer" || f.type === "number" ? "number" : "text"}
              min={f.minimum}
              max={f.maximum}
              value={values[f.name] ?? ""}
              onChange={(e) => setValues({ ...values, [f.name]: e.target.value })}
            />
          </label>
        ))
      ) : (
        <label className="field">
          args (JSON)
          <textarea name="args" value={raw} onChange={(e) => setRaw(e.target.value)} />
        </label>
      )}
      <button type="submit">Run</button>
      {out ? (
        out.ok ? <pre className="json">{JSON.stringify(out.value, null, 2)}</pre>
        : <p role="alert" className="error">{String(out.value)}</p>
      ) : null}
    </form>
  ); // prettier-ignore
}

function Apis({ apis }: { apis: CatalogEntry[] }) {
  return (
    <>
      <h3>APIs</h3>
      <table className="labs">
        <tbody>
          {apis.map((a) => (
            <tr key={a.name}>
              <th scope="row">{a.name}</th>
              <td>{a.protocol}{a.port ? ` :${a.port}` : ""}</td>
              <td>{a.spec ?? ""}</td>
              <td className="muted">{a.description ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  ); // prettier-ignore
}

export function Logs({ state }: { state: NodeState }) {
  const [min, setMin] = useState("info");
  const lines = state.logs.filter((l) => atLeast(l.level, min));
  return (
    <div className="panel">
      <h3>
        Logs{" "}
        <select aria-label="minimum level" value={min} onChange={(e) => setMin(e.target.value)}>
          {LEVELS.map((l) => (
            <option key={l}>{l}</option>
          ))}
        </select>
      </h3>
      <ol className="log" aria-label="logs">
        {lines.map((l) => (
          <li key={l.seq} className={`lvl-${l.level}`}>
            <span className="muted small">{new Date(l.ts).toLocaleTimeString()}</span> {l.level}{" "}
            {l.message}
            {Object.keys(l.fields).length ? <span className="muted"> {JSON.stringify(l.fields)}</span> : null}
          </li>
        ))}
      </ol>
    </div>
  ); // prettier-ignore
}

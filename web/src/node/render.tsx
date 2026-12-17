// Renders an inspector's result by its `ui` hint (README: table, kv, timeseries,
// json, log). A hint is advice: a result that doesn't fit its hint falls back to
// JSON rather than failing, because node authors make mistakes and the page must
// still show what came back.
import type { ReactNode } from "react";

export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };

const isRecord = (v: unknown): v is Record<string, Json> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

export function cell(v: Json | undefined): string {
  if (v === undefined || v === null) return "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

// Columns in first-seen order across all rows, so a key missing from row 0 still
// gets a column. The output schema's property order wins where it's given.
export function columns(rows: Record<string, Json>[], schema?: unknown): string[] {
  const order: string[] = [];
  const props = isRecord(schema) && isRecord(schema.items) ? schema.items.properties : undefined;
  if (isRecord(props)) order.push(...Object.keys(props));
  for (const r of rows) for (const k of Object.keys(r)) if (!order.includes(k)) order.push(k);
  return order;
}

export function JsonView({ value }: { value: unknown }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}

export function Sparkline({ values, width = 160, height = 32 }: {
  values: number[]; width?: number; height?: number;
}) { // prettier-ignore
  if (values.length < 2) return null;
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  const pts = values
    .map((v, i) => `${((i / (values.length - 1)) * width).toFixed(1)},${(height - ((v - lo) / span) * height).toFixed(1)}`)
    .join(" "); // prettier-ignore
  return (
    <svg className="spark" width={width} height={height} role="img" aria-label="trend">
      <polyline points={pts} fill="none" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export function renderResult(
  ui: string | null | undefined,
  value: unknown,
  opts: { schema?: unknown; history?: number[] } = {},
): ReactNode {
  switch (ui) {
    case "table": {
      if (!Array.isArray(value) || !value.every(isRecord)) break;
      if (value.length === 0) return <p className="muted">No rows.</p>;
      const cols = columns(value, opts.schema);
      return (
        <table className="labs inspector-table">
          <thead>
            <tr>
              {cols.map((c) => (
                <th key={c} scope="col">{c}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {value.map((row, i) => (
              <tr key={i}>
                {cols.map((c) => (
                  <td key={c}>{cell(row[c])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      );
    }
    case "kv": {
      if (!isRecord(value)) break;
      return (
        <dl className="kv">
          {Object.entries(value).map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{cell(v)}</dd>
            </div>
          ))}
        </dl>
      );
    }
    case "timeseries": {
      if (typeof value !== "number") break;
      return (
        <div className="ts">
          <strong>{value}</strong> <Sparkline values={[...(opts.history ?? []), value]} />
        </div>
      );
    }
    case "log": {
      if (!Array.isArray(value)) break;
      return (
        <ol className="log">
          {value.map((line, i) => (
            <li key={i}>{typeof line === "string" ? line : JSON.stringify(line)}</li>
          ))}
        </ol>
      );
    }
  }
  return <JsonView value={value} />;
}

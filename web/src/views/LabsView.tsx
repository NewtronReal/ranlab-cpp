import type { LabSummary } from "../api/client";

const STATUS_CLASS: Record<string, string> = {
  deployed: "ok",
  deploying: "busy",
  destroying: "busy",
  failed: "bad",
  defined: "idle",
};

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge ${STATUS_CLASS[status] ?? "idle"}`}>{status}</span>;
}

export function LabsView({ labs, error }: { labs: LabSummary[] | null; error: string | null }) {
  if (error) return <p role="alert" className="error">Cannot load labs: {error}</p>;
  if (labs === null) return <p className="muted">Loading labs…</p>;
  if (labs.length === 0) {
    return (
      <p className="muted">
        No labs yet. Create one with <code>ranlab create lab.json</code> or{" "}
        <code>POST /api/v1/labs</code>.
      </p>
    );
  }
  return (
    <table className="labs">
      <caption>Labs</caption>
      <thead>
        <tr>
          <th scope="col">Name</th>
          <th scope="col">Status</th>
          <th scope="col">Nodes</th>
          <th scope="col">Links</th>
          <th scope="col">Updated</th>
        </tr>
      </thead>
      <tbody>
        {labs.map((lab) => (
          <tr key={lab.name}>
            <th scope="row">
              <a href={`#/labs/${encodeURIComponent(lab.name)}`}>{lab.name}</a>
              {lab.description ? <div className="muted small">{lab.description}</div> : null}
            </th>
            <td>
              <StatusBadge status={lab.status} />
              {lab.error ? <div className="error small">{lab.error}</div> : null}
            </td>
            <td>{lab.nodes}</td>
            <td>{lab.links}</td>
            <td>
              <time dateTime={lab.updated}>{new Date(lab.updated).toLocaleString()}</time>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

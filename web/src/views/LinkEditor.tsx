// Change one link at runtime: switch, VLANs, up/down, impairment (tc netem).
// Sends only what changed; a deployed lab's port follows at once.
import { useState } from "react";

import { ApiError, type Client, unwrap } from "../api/client";
import {
  formFor,
  IMPAIRMENT_FIELDS,
  linkPatch,
  type LinkForm,
  type TopologyLink,
} from "../topology/linkPatch";

interface Problem {
  path: string;
  message: string;
}

export function LinkEditor({
  client,
  lab,
  link,
  switches,
  onDone,
}: {
  client: Client;
  lab: string;
  link: TopologyLink;
  switches: string[];
  onDone: (message: string) => void;
}) {
  const [form, setForm] = useState<LinkForm>(() => formFor(link));
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [busy, setBusy] = useState(false);
  const set = (change: Partial<LinkForm>) => setForm((f) => ({ ...f, ...change }));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const built = linkPatch(link, form);
    setProblems([]);
    if ("error" in built) return setError(built.error);
    if (Object.keys(built.patch).length === 0) return setError("nothing changed");
    setError(null);
    setBusy(true);
    const params = { path: { lab, link: link.id } };
    unwrap(client.PATCH("/api/v1/labs/{lab}/links/{link}", { params, body: built.patch }))
      .then((r) =>
        onDone(
          r.applied
            ? `${link.id}: ${r.changed ? "the port changed" : "the port already matched"}`
            : `${link.id}: saved; it applies when the lab is deployed`,
        ),
      )
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : String(err));
        setProblems(err instanceof ApiError ? ((err.problem.problems as Problem[] | null) ?? []) : []);
      })
      .finally(() => setBusy(false));
  };

  return (
    <form className="link-editor" aria-label={`edit ${link.id}`} onSubmit={submit} noValidate>
      <h3>Edit {link.id}</h3>
      <label>
        Switch
        <select value={form.switch} onChange={(e) => set({ switch: e.target.value })}>
          {switches.map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
      </label>
      <label>
        Mode
        <select
          value={form.mode}
          onChange={(e) => set({ mode: e.target.value as LinkForm["mode"] })}
        >
          <option value="access">access</option>
          <option value="trunk">trunk</option>
        </select>
      </label>
      <label>
        {form.mode === "access" ? "VLAN" : "VLANs (comma separated)"}
        <input value={form.vlans} onChange={(e) => set({ vlans: e.target.value })} />
      </label>
      <label>
        State
        <select
          value={form.state}
          onChange={(e) => set({ state: e.target.value as LinkForm["state"] })}
        >
          <option value="up">up</option>
          <option value="down">down</option>
        </select>
      </label>
      <fieldset>
        <legend>Impairment (tc netem, towards the node)</legend>
        {IMPAIRMENT_FIELDS.map((f) => (
          <label key={f.key}>
            {f.label}
            <input
              type="number"
              min="0"
              step={f.step}
              value={form.impairment[f.key]}
              onChange={(e) =>
                set({ impairment: { ...form.impairment, [f.key]: e.target.value } })
              }
            />
          </label>
        ))}
      </fieldset>
      <button type="submit" disabled={busy}>
        {busy ? "Applying…" : "Apply"}
      </button>{" "}
      <button type="button" onClick={() => onDone("")}>
        Cancel
      </button>
      {error ? <p role="alert" className="error">{error}</p> : null}
      {problems.length > 0 ? (
        <ul className="problems">
          {problems.map((p) => (
            <li key={p.path + p.message}>
              <code>{p.path || "/"}</code> {p.message}
            </li>
          ))}
        </ul>
      ) : null}
    </form>
  );
}

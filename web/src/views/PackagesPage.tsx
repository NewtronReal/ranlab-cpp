import { useCallback, useEffect, useState } from "react";

import { ApiError, type Client, type Schemas, unwrap } from "../api/client";

type Pkg = Schemas["PackageInfo"];
interface Problem {
  path?: string;
  message?: string;
}

// The upload goes as raw bytes (application/zip), the way `ranlab pkg import`
// and curl send it: no multipart form, the body *is* the package.
export async function uploadPackage(client: Client, file: Blob): Promise<Pkg> {
  return unwrap(
    client.POST("/api/v1/packages", {
      body: file as unknown as string,
      bodySerializer: (b: unknown) => b as BodyInit,
      headers: { "Content-Type": "application/zip" },
    }),
  );
}

export function PackagesPage({ client }: { client: Client }) {
  const [pkgs, setPkgs] = useState<Pkg[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [upload, setUpload] = useState<
    { state: "busy" } | { state: "ok"; pkg: Pkg } | { state: "failed"; detail: string; problems: Problem[] } | null
  >(null); // prettier-ignore

  const reload = useCallback(() => {
    unwrap(client.GET("/api/v1/packages"))
      .then((p) => {
        setPkgs(p);
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [client]);
  useEffect(reload, [reload]);

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    setUpload({ state: "busy" });
    try {
      const pkg = await uploadPackage(client, file);
      setUpload({ state: "ok", pkg });
      setSelected(pkg.ref);
      reload();
    } catch (e) {
      const problems = e instanceof ApiError ? ((e.problem.problems as Problem[] | null) ?? []) : [];
      setUpload({ state: "failed", detail: e instanceof Error ? e.message : String(e), problems });
    }
  };

  const chosen = pkgs?.find((p) => p.ref === selected);
  return (
    <section>
      <h2>Packages</h2>
      <div className="panel">
        <label className="field">
          Import a package (.rlpkg)
          <input type="file" accept=".rlpkg,.zip,application/zip" onChange={(e) => void onFile(e.target.files?.[0])} />
        </label>
        {upload?.state === "busy" ? <p className="muted">Uploading and checking…</p> : null}
        {upload?.state === "ok" ? <p className="ok-text">Imported {upload.pkg.ref}.</p> : null}
        {upload?.state === "failed" ? (
          <div role="alert" className="error">
            <p>{upload.detail}</p>
            {upload.problems.length > 0 ? (
              <ul aria-label="problems">
                {upload.problems.map((p, i) => (
                  <li key={i}>{p.path ? <code>{p.path}</code> : null} {p.message}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>
      {error ? <p role="alert" className="error">{error}</p> : null}
      {pkgs === null ? <p className="muted">Loading…</p> : null}
      {pkgs?.length === 0 ? <p className="muted">No packages yet. Build one with <code>ranlab pkg build DIR</code>.</p> : null}
      {pkgs && pkgs.length > 0 ? (
        <table className="labs">
          <thead>
            <tr>
              <th scope="col">Package</th>
              <th scope="col">Kind</th>
              <th scope="col">Imported</th>
              <th scope="col">Digest</th>
            </tr>
          </thead>
          <tbody>
            {pkgs.map((p) => (
              <tr key={p.ref} className={p.ref === selected ? "selected" : ""}>
                <th scope="row">
                  <button type="button" className="link" onClick={() => setSelected(p.ref)}>{p.ref}</button>
                  <div className="small muted">{String(p.manifest.description ?? "")}</div>
                </th>
                <td>{p.kind}</td>
                <td>{new Date(p.imported).toLocaleString()}</td>
                <td><code title={p.sha256}>{p.sha256.slice(0, 12)}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {chosen ? <PackageDetail pkg={chosen} /> : null}
    </section>
  ); // prettier-ignore
}

type M = Record<string, unknown>;
const list = (v: unknown): M[] => (Array.isArray(v) ? (v as M[]) : []);

export function PackageDetail({ pkg }: { pkg: Pkg }) {
  const m = pkg.manifest;
  const runtime = (m.runtime ?? {}) as M;
  const sdk = (m.sdk ?? {}) as M;
  const stages = Array.isArray(m.stages) ? (m.stages as string[]) : [];
  return (
    <div className="panel" aria-label={`package ${pkg.ref}`}>
      <h3>{pkg.ref}</h3>
      <dl className="kv">
        <div><dt>command</dt><dd><code>{(runtime.command as string[] | undefined)?.join(" ") ?? "(the image's)"}</code></dd></div>
        <div><dt>capabilities</dt><dd>{((runtime.capabilities as string[] | undefined) ?? []).join(", ") || "none"}</dd></div>
        <div><dt>SDK</dt><dd>{sdk.language ? `${String(sdk.language)}${sdk.required ? " (required)" : ""}` : "none"}</dd></div>
        <div><dt>stages</dt><dd>{stages.join(" → ") || "none"}</dd></div>
        <div><dt>consumes</dt><dd>{((m.consumes as string[] | undefined) ?? []).join(", ") || "nothing"}</dd></div>
        <div><dt>image</dt><dd className="muted">built at the first deploy, then cached by this digest</dd></div>
      </dl>
      <h4>Interfaces</h4>
      <table className="labs">
        <tbody>
          {list(m.interfaces).map((i) => (
            <tr key={String(i.name)}>
              <th scope="row">{String(i.name)}</th>
              <td>{String(i.role ?? "")}</td>
              <td>{i.mode === "trunk" ? `trunk ${list(i.vlans).join(",")}` : `access ${String(i.vlan ?? "")}`}</td>
              <td>{i.mtu ? `MTU ${String(i.mtu)}` : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {list(m.apis).length > 0 ? (
        <>
          <h4>APIs</h4>
          <ul>
            {list(m.apis).map((a) => (
              <li key={String(a.name)}>{String(a.name)}: {String(a.protocol)}{a.port ? ` :${String(a.port)}` : ""}</li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  ); // prettier-ignore
}

import { lazy, Suspense, useMemo } from "react";

import { type Client, makeClient } from "./api/client";
import type { EventOptions } from "./hooks/useEvents";
import { useHashRoute } from "./hooks/useHashRoute";
import { useLabs } from "./hooks/useLabs";
import { LabsView } from "./views/LabsView";

export interface AppProps {
  client?: Client;
  stream?: Pick<EventOptions, "WebSocketImpl" | "url">;
}

// The lab page pulls in React Flow (~250 kB). Loading it on demand keeps the labs
// list small: Vite emits it as a separate chunk, fetched on the first lab visit.
const LabPage = lazy(() => import("./views/LabPage").then((m) => ({ default: m.LabPage })));
const NodePage = lazy(() => import("./views/NodePage").then((m) => ({ default: m.NodePage })));

export function App({ client, stream }: AppProps) {
  const api = useMemo(() => client ?? makeClient(), [client]);
  const route = useHashRoute();
  const lab = route[0] === "labs" ? route[1] : undefined;
  const node = lab && route[2] === "nodes" ? route[3] : undefined;
  const s = stream ? { stream } : {};
  return (
    <div className="app">
      <header>
        <h1>
          <a href="#/">ranlab</a>
        </h1>
      </header>
      <main>
        {lab ? (
          <Suspense fallback={<p className="muted">Loading…</p>}>
            {node ? (
              <NodePage key={`${lab}/${node}`} client={api} lab={lab} node={node} {...s} />
            ) : (
              <LabPage key={lab} client={api} lab={lab} {...s} />
            )}
          </Suspense>
        ) : (
          <Labs client={api} {...(stream ? { stream } : {})} />
        )}
      </main>
    </div>
  );
}

function Labs({ client, stream }: { client: Client; stream?: AppProps["stream"] }) {
  const { labs, error, stream: live } = useLabs(client, stream);
  return (
    <>
      <span className={`stream ${live}`} title="event stream">
        {live === "live" ? "● live" : `○ ${live}`}
      </span>
      <LabsView labs={labs} error={error} />
    </>
  );
}

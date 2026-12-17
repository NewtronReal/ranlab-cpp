import { useMemo } from "react";

import { type Client, makeClient } from "./api/client";
import type { EventOptions } from "./hooks/useEvents";
import { useLabs } from "./hooks/useLabs";
import { LabsView } from "./views/LabsView";

export interface AppProps {
  client?: Client;
  stream?: Pick<EventOptions, "WebSocketImpl" | "url">;
}

export function App({ client, stream }: AppProps) {
  const api = useMemo(() => client ?? makeClient(), [client]);
  const { labs, error, stream: live } = useLabs(api, stream);
  return (
    <div className="app">
      <header>
        <h1>ranlab</h1>
        <span className={`stream ${live}`} title="event stream">
          {live === "live" ? "● live" : `○ ${live}`}
        </span>
      </header>
      <main>
        <LabsView labs={labs} error={error} />
      </main>
    </div>
  );
}

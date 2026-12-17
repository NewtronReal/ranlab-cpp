# ranlab web

The UI: React 19 + TypeScript + Vite. It holds no logic of its own; it shows API
state (README, "Frontend").

```sh
make web/node_modules   # npm ci (scripts disabled, see .npmrc)
make serve              # ranlab-api on :8080, in another terminal
cd web && npm run dev   # http://localhost:5173, /api proxied to :8080
```

- `src/api/schema.ts` is **generated** from `api/openapi.yaml` (`npm run gen:api`,
  or `make openapi` from the root, which regenerates both). Don't edit it. CI fails
  when it is out of date.
- `src/api/client.ts`: the typed client (openapi-fetch) and `ApiError` (problem+json).
- `src/hooks/useEvents.ts`: the WebSocket event stream (resume by seq, dedupe,
  backoff).
- `make web-test`: types, the generated client, unit tests, and the live gate
  against a real `ranlab serve`.

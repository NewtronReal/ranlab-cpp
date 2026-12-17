# Phase 24: the web UI scaffold, a generated client, and live events

## What was built
- `web/`: a Vite + React 19 + TypeScript project, written by hand (no generator).
  Versions are pinned exactly, plus a lockfile. `.npmrc` turns off dependency
  install scripts.
- `src/api/schema.ts` is **generated** from `api/openapi.yaml` by
  openapi-typescript. `src/api/client.ts` is the typed client (openapi-fetch), plus
  `ApiError`, which keeps the problem+json fields.
- `src/hooks/useEvents.ts`: the WebSocket event stream as a hook. It resumes by
  `seq`, drops repeats, reports gaps, and reconnects with backoff.
- `src/hooks/useLabs.ts` and `src/views/LabsView.tsx`: the labs page, live.
- **Tests.**
  - Unit tests (vitest + jsdom + Testing Library) use a fake WebSocket and a fake
    fetch.
  - **The gate**, `scripts/live-gate.sh`, starts a real `ranlab serve` with a
    throwaway database. The page lists its lab, goes live, and a second lab created
    through the API appears by itself, over the real WebSocket.
- Make targets:
  - `web` (build);
  - `web-test` (types, client is current, tests, gate; part of `make all`);
  - `make openapi` now regenerates the TS client too.

  CI has a `web` job.

## Concepts
- **Codegen from OpenAPI.** The API's spec is the contract. `openapi-typescript`
  turns it into TypeScript types (`paths`, `components`). `openapi-fetch` is a thin
  `fetch` wrapper typed by them. So `client.GET("/api/v1/labs")` knows the route
  exists and the result is `LabSummary[]`. A renamed field becomes a compile
  error, not a blank cell in the browser.
  - The generated file is committed, so reviewers see API changes as diffs.
  - CI regenerates it and fails if it differs (`check:api`), just like
    `api/openapi.yaml` itself.
- **"No logic in the UI".** The REST API is the source of truth. An event says
  "something changed", and the view fetches again. It does not patch its own copy.
  This is slower in theory, but it can't drift.
- **Ordering against a stream (the classic race).**
  - Fetch-then-subscribe misses changes made in between.
  - So: read the newest seq, *then* fetch the list, *then* stream events after
    that seq. A change in the window arrives twice (once in the list, once as an
    event), and that is harmless.
  - This is the same subscribe-before-replay idea the server uses (Phase 16), seen
    from the client.
- **My first version was wrong.** It connected with a huge `after` to mean "from
  now". But the server's live loop skips events with `seq <= after`, so it would
  have received *nothing*, ever. Reading the server code before trusting the
  shortcut caught it.
- **Hooks and effects.**
  - `useEffect` with a dependency list says when to connect again (the filter
    changed) and returns a cleanup (close the socket, cancel the timer).
  - Callbacks live in a `useRef`, so a new `onEvent` each render doesn't reconnect.
  - A `generation` counter ignores answers to superseded requests (stale responses
    arriving late).
- **At-least-once on the client.** Keep `last` across reconnects, resume with
  `after=last`, and drop `seq <= last`. Backoff starts at 0.5 s, doubles to 10 s,
  and resets after a healthy `live`.
- **Testing time and sockets.**
  - `vi.useFakeTimers()` moves time by hand, so the backoff is tested to the
    millisecond.
  - The fake WebSocket lets the test play the server: `send`, and `drop(1013)`.
  - The fake fetch records calls, so the *order* (seq, then list) is asserted.
- **Supply chain.** Exact versions plus a lockfile, `npm ci` in CI (it installs
  exactly the lockfile), and `ignore-scripts` (no postinstall code runs). The
  versions were chosen for the Node here (20.19): the newest vitest and jsdom need
  Node 22, so vitest 4.1 and jsdom 27.4.

## Problems hit
- **The "from now" bug** (above). Fixed with the explicit three-step order.
- **The newest test tools require Node 22.** I checked `engines` with
  `npm view <pkg> engines.node` before installing and picked the newest versions
  that support Node 20.
- **`process` unknown in `vite.config.ts`.** Fixed by adding `@types/node` (pinned
  to 20.x, to match the runtime).

## Sabotage checks (each made a test fail, then reverted)
1. No dedupe: two hook tests fail.
2. Reconnect from the original seq instead of the last one seen: the reconnect test
   fails.
3. Fetch the list before reading the seq: the page test fails (it asserts the
   order).

## Debugging
- **"Loading labs…" forever.** Is the API on :8080 (`make serve`)? In development,
  Vite proxies `/api` there; `RANLAB_API` changes the target.
- **The badge says "○ connecting" and never "● live".** The WebSocket can't
  connect. Check the proxy has `ws: true`, then the API's log. In the browser's
  devtools, the Network → WS tab shows the frames.
- **A type error after an API change.** Run `make openapi` (regenerates the spec
  and the client) and commit both.
- **`npm ci` fails.** The lockfile and package.json disagree. Run `npm install` in
  `web/` and commit the lockfile.

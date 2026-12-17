# Phase 25: the live topology view

## What was built
- **`#/labs/<name>`, the lab page.**
  - A React Flow graph of the lab. Switches sit in the middle and nodes either
    side. Nodes and switches are coloured by health. Each link is labelled
    `iface · VLAN 100` (or `trunk 100,200`) and shows live rates.
  - Below it, a ports table: link, host port name, switch, VLANs, state, and
    traffic.
- **`src/topology/graph.ts`.** `toGraph(topology, rates)` turns the API's
  `Topology` into nodes and edges. It is a **pure function**, so every decision
  (layout, colour, label, which side an edge leaves from) is unit-tested without a
  browser.
- **`src/hooks/useLab.ts`.** It uses the same "newest seq → REST → stream" order
  as the labs page, then:
  - `lab.status` and `node.agent` events refetch the topology;
  - `port.stats` events update the rates *in place* (no refetch).
- **`src/hooks/useHashRoute.ts`.** A 15-line router on `location.hash`.
- **The lab page is lazy-loaded.** React Flow lives in its own chunk, so the labs
  list stays at 73 kB gzipped.
- **`scripts/fake-netd.py`.** A netd stand-in that needs no root. It speaks the
  real protocol, reports the lab as wired, and its counters grow. It refuses every
  change.
- **The gate** (`make web-gate`, part of `make all`): the live test opens
  two-node-vlan against a real `ranlab serve` backed by the fake netd. It checks:
  - three nodes, the switch with its `rlbr-…` bridge name, and `c:eth1` on VLAN 200
    and up;
  - the rate reaches about 50 pps through the whole real path: fake counters → the
    API's poller → `port.stats` over the WebSocket → the page.
- **Also checked in a real browser.** A headless Chromium screenshot confirmed what
  jsdom can't: React Flow actually lays out and draws.

## Concepts
- **Separate "what to draw" from "how to draw".** React Flow takes plain arrays of
  `{id, position, data}` nodes and `{source, target, label}` edges. All the
  domain knowledge lives in `toGraph`; the components only paint `data`. This is
  the same split as `decode.py` versus the API route in Phase 23.
- **Health is derived, not stored.**
  - A node is `ok` if its container runs.
  - It is `busy` while the lab is deploying or destroying.
  - It is `bad` if the lab is deployed or failed but the container isn't running
    (it should be, and isn't).
  - Otherwise it is `idle`.

  Links use the same idea with "present in netd". A link that is present but down
  is `bad` and dashed.
- **Deterministic layout.** The same lab draws the same way every time. People
  build a mental map ("c is bottom left"), and a force layout that reshuffles
  breaks it.
- **Handles.** A React Flow node has connection points ("handles"). Nodes on the
  left connect from their right handle to the switch's left handle, so edges never
  cross through a box.
- **Two update paths for one screen.** The topology changes rarely and is
  refetched. Rates change every second and arrive *in* the event, so they're
  applied in place. Refetching on every `port.stats` would be one HTTP request per
  port per second, for nothing (sabotage 3 below).
- **Code splitting.** `lazy(() => import("./views/LabPage"))` makes Vite emit a
  separate file, fetched the first time a lab is opened. `<Suspense>` shows a
  fallback meanwhile.
- **jsdom isn't a browser.** It has no layout: React Flow needs `ResizeObserver`
  and `DOMMatrixReadOnly`. `tests/setup.ts` stubs them.
  - The tests check structure (nodes, labels, classes), not pixels.
  - The pixels were checked once with headless Chromium:
    `chromium-browser --headless --screenshot=out.png URL`.
- **Fakes at the edges, real in the middle.**
  - The unit tests fake fetch and the WebSocket.
  - The gate fakes only netd: the API, its poller, the event bus and the WebSocket
    are all real.
  - The real netd is covered by the root-only fabric scenario.

## Problems hit
- **The first `port.stats` is always 0 pps.** A rate needs two samples. My first
  gate accepted any "N pps", so 0 would have passed. It now waits for a rate above
  30 and checks it is below 70.
- **I guessed the lab file's link format** (nested objects) in the fake netd.
  Running it against the real client showed it was flat
  (`{node, iface, switch, mode, vlan}`).
- **The fake left its socket file behind on SIGTERM.** Python's default SIGTERM
  handler exits without running `finally`. Fixed by mapping SIGTERM to
  `sys.exit(0)`, which does.
- **A Vite server outlived my screenshot script.** Killing the `( … ) &` subshell
  doesn't kill the `npm exec` and `node` children. Fixed with
  `exec node_modules/.bin/vite`, so the PID I hold *is* Vite.
- **Vite bound only `localhost` (IPv6 `::1`),** while Chromium tried 127.0.0.1. Fixed
  with `--host 127.0.0.1`.
- **"The screenshot has no labels".** It did: the preview was downscaled. Cropping
  and zooming showed them. Check the DOM (`--dump-dom`) before "fixing" CSS.

## Sabotage checks (each made a test fail, then reverted)
1. A running container is `idle` instead of `ok`: the colour test and the page test
   fail.
2. Edges always leave on the right: the handles test fails.
3. `port.stats` also refetches the topology: the page test fails (it counts
   topology requests).

## Debugging
- **An empty graph area.** Does the container have a height? React Flow fills its
  parent; `.topology` sets `height: 70vh`. Then check the devtools console.
- **Everything grey while the lab is "deployed".** Health comes from
  `GET /api/v1/labs/<lab>/topology`. Look at `container.running` and
  `links[].present` there; `warnings` says if Docker or netd couldn't be asked.
- **Rates stuck at 0.** Is netd capturing (`capture_stats`)? Is the poller running
  (the API's log)? Are `port.stats` events arriving (devtools → Network → WS)?
- **Try the UI without root:** see "Trying it without root" in `web/README.md`.

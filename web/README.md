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

## Trying it without root

`scripts/fake-netd.py` speaks netd's protocol and pretends a lab is wired. It
reports the switches and ports as present, with steadily growing counters. With
`--dry-fabric` it also accepts and records changes, so a real deploy works
(containers start; veths and bridges exist only in the fake). It touches nothing
on the host:

```sh
scripts/fake-netd.py --socket /tmp/fake-netd.sock --lab examples/labs/two-node-vlan.json &
.venv/bin/ranlab serve --netd-socket /tmp/fake-netd.sock &
curl -X POST -H 'Content-Type: application/json' \
  --data-binary @examples/labs/two-node-vlan.json localhost:8080/api/v1/labs
cd web && npm run dev    # open http://localhost:5173/#/labs/two-node-vlan
```

The demo lab (PTP GM + O-DU + O-RU) the same way, with real containers:

```sh
scripts/fake-netd.py --socket /tmp/fake-netd.sock --dry-fabric &
RANLAB_INIT_BINARY=off .venv/bin/ranlab serve --netd-socket /tmp/fake-netd.sock &
for p in ptp-gm dummy-odu dummy-oru; do
  .venv/bin/ranlab pkg build -o /tmp/$p.rlpkg examples/nodes/$p
  curl -X POST -H 'Content-Type: application/zip' --data-binary @/tmp/$p.rlpkg localhost:8080/api/v1/packages
done
curl -X POST -H 'Content-Type: application/json' --data-binary @examples/labs/fh-smoke.json localhost:8080/api/v1/labs
curl -X POST localhost:8080/api/v1/labs/fh-smoke/deploy
# open http://localhost:5173/#/labs/fh-smoke ; POST .../destroy when done
```

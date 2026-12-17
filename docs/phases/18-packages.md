# Phase 18: package nodes (manifest, store, image cache, `ranlab pkg`)

## What was built
- `packages/manifest.py`:
  - `parse_manifest` checks `node.json` against the schema;
  - it also checks what a schema can't express: duplicate interfaces, a health stage
    that isn't in `stages`, and files the manifest names that aren't in the zip;
  - `check_capabilities` enforces the allowlist.
- `packages/build.py`: `ranlab pkg build DIR` zips a directory *reproducibly* and
  checks the result with the importer's code.
- `packages/store.py`: `PackageStore`. Files are stored as `<sha256>.rlpkg`, with the
  metadata in SQLite (migration 2). `name@version` is immutable.
- `packages/images.py`: `PackageResolver` builds the image (cached by the package
  digest) or pulls `image`, and returns `ResolvedPackage`.
- Reconciler:
  - package nodes are resolved *before* anything starts;
  - a lab link must use an interface the package declares;
  - the package supplies image, command, env and capabilities; the lab's `env`
    overrides the package's.
- API: `POST /api/v1/packages` (`application/zip`), `GET /api/v1/packages`,
  `GET /api/v1/packages/{name@version}`, and a `package.imported` event.
- CLI: `ranlab pkg build|import|list`, local or via `--api`.
- `examples/nodes/dummy-oru`: Dockerfile and a shell simulator that walks its stages.
- **Gate:** `test_packages_docker.py` builds the dummy O-RU from its zip, deploys it
  (under ranlab-init when built), and reads `stage carrier-active` from its logs.

## Concepts
- **Content addressing.** A package is named by the sha256 of its bytes.
  - Same bytes, same name, on every machine.
  - The stored file is re-hashed on every open, so tampering is detected.
  - The image tag includes the digest (`ranlab-pkg/dummy-oru:1.2.0-<sha12>`) and
    carries it as a label. A cache hit means "built from exactly these bytes"; a
    changed package can never reuse a stale image.
- **Immutable versions.** Re-importing identical bytes is a no-op (HTTP 200). Different
  bytes under an existing `name@version` give 409: publish a new version instead.
  Otherwise `dummy-oru@1.2.0` could mean two different things.
- **Reproducible zips.** Sorted entries, a fixed timestamp (1980-01-01, the zip
  epoch) and modes normalized to 0644/0755. Building twice gives identical bytes,
  hence the same digest and a cache hit.
- **Least privilege.**
  - A package may ask only for capabilities on the allowlist (`NET_RAW`, `NET_ADMIN`,
    `NET_BIND_SERVICE`, `SYS_NICE`, `IPC_LOCK`), all scoped to the node's own
    namespaces.
  - Anything else (`SYS_ADMIN`, `SYS_MODULE`, `SYS_TIME` ...) needs an admin to set
    `RANLAB_ALLOW_CAPS`. This is checked at import *and* again at deploy (the policy
    may have changed).
  - `privileged` can't even be written: the schema has no such field, and unknown
    fields are errors.
- **Atomic file writes.** Write `x.partial`, `fsync`, then `os.replace` to the final
  name. After a crash there is either no file or a complete one.
- **Docker build API.** docker-py `images.build(path=context, dockerfile=..., buildargs,
  labels)` sends the context directory as a tar to the daemon. The package keeps its
  Dockerfile beside the context, so it is copied in as `.ranlab.Dockerfile`.
- **Fail before side effects.** Every package is resolved (store, policy, image) and
  every link is checked against the declared interfaces before the first container
  starts. A typo leaves nothing half-deployed.
- **Streaming upload limit.** The route counts bytes while receiving, never trusting
  `Content-Length`.

## Problems hit
- My tests wrote lab links with an `id` field, which the lab schema doesn't have; the
  reconciler's error message used it too. Links are now named `node.iface`.
- With both `build` and `image` set, `oneOf` fails on *both* branches (each says "not
  the other"), so jsonschema reports "not valid under any of", not "valid under each
  of". The test expectation was fixed.
- Two existing tests encoded old behaviour ("package nodes not supported", "db version
  is 1") and were updated. The second now compares with `len(MIGRATIONS)`, so it won't
  break again at the next migration.
- Sabotage check: with the cache-hit line disabled, the gate test fails with
  `builds == 2`, so the test really measures the cache.

## Debugging
- `ranlab pkg build examples/nodes/dummy-oru` prints the digest. Build twice and the
  digests must match; if not, something nondeterministic got into the zip.
- `ranlab pkg list`; files are under `~/.local/state/ranlab/packages/` (or
  `$RANLAB_PACKAGES`).
- `docker images --filter label=io.ranlab.pkg.sha256`: which images came from
  packages, and from which digest (`docker inspect`).
- Build failure: `ImageBuildError` carries the end of Docker's build log (HTTP 502 via
  the API). To reproduce by hand: unzip the package into an empty directory, then run
  `docker build -f Dockerfile context/`.
- "has no interface 'x' (declared: ...)": the lab links an interface the package
  doesn't declare in `node.json`.
- "capabilities outside the allowlist": decide whether the node really needs it; if it
  does, set `RANLAB_ALLOW_CAPS` on the API server.

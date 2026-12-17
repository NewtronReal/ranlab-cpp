# Phase 10: nodes as Docker containers (docker-py)

## What was built
- `controller/src/ranlab_controller/runtime/docker.py`:
  - pure functions `container_spec()`, `container_name()`, `mgmt_network_name()` that
    decide what a node's container should be (unit tested without Docker);
  - `DockerRuntime`: `ensure_network`, `ensure_node` (idempotent, returns the PID),
    `node_pid`, `list_lab`, `remove_lab`.
- `ranlab up FILE` and `ranlab down LAB` (containers only; Phase 12 adds the fabric).
- `python -m ranlab_controller` works too (`__main__.py`).
- 5 unit tests and 8 tests against the real Docker Engine (skipped when Docker is
  unreachable), each with a random lab name and guaranteed cleanup.

## Concepts
- **The Docker Engine API.** `docker` (the CLI) and docker-py are both HTTP clients for
  the daemon at `/var/run/docker.sock`. `client.containers.create(...)` is
  `POST /containers/create`. Being in the `docker` group means being able to ask the
  root daemon to do anything, which is effectively root.
- **Labels record ownership.** Every object carries `io.ranlab.managed=true` and
  `io.ranlab.lab=<lab>`. `down` deletes by label, so it can never remove a stranger's
  container that merely has a similar name; a foreign container with our exact name
  makes `up` stop with an error instead of adopting it.
- **Desired state and drift.** `container_spec()` is the desired state. Its hash is
  stored as `io.ranlab.spec`; if the running container's hash differs (changed image,
  command, env, capabilities), it is replaced. Equal hash: nothing happens. This is
  the same idea a Kubernetes controller uses.
- **Idempotency:** `up` twice gives the same container IDs and PIDs.
- **The PID is the bridge to netd.** A container is a set of namespaces around a
  process. `State.Pid` is that process on the host, and `/proc/<pid>/ns/net` is the
  container's network namespace: exactly what `Netns::from_pid` in Phase 8 opens.
- **Management vs lab networks.** Docker networks are only used for the management
  network `ranlab-mgmt-<lab>`. Lab links (fronthaul) need VLANs, trunks and netem on
  every port, which Docker networks do not offer, so netd builds them itself.
- **Lazy imports.** `ranlab validate` doesn't import docker-py, so it works where only
  the core package is installed.

## Problems hit
- **Permission denied on `/proc/<pid>/ns/net`.** Opening another user's namespace file
  needs ptrace-level access (`PTRACE_MODE_READ`): root, or `CAP_SYS_PTRACE`. Docker
  runs containers as root, so **netd will need `CAP_SYS_PTRACE` and `CAP_SYS_ADMIN`
  (for `setns`) besides `CAP_NET_ADMIN`**. Recorded for Phase 12.
- **A racy test.** "`false` must fail `up`" passed or failed depending on timing: the
  container can still be running when we check. Startup can't prove a node stays up;
  liveness is the agent hub's job (Phase 19). Replaced with two deterministic tests: a
  missing executable fails at start; an exited container's PID query explains itself.
- `parse()` takes only the JSON (the tests guessed a second argument).
- ruff: `contextlib.suppress` instead of `try/except/pass`; no `%`-formatting.

## Debugging
- What does ranlab own? `docker ps -a --filter label=io.ranlab.managed=true` and
  `docker network ls --filter label=io.ranlab.managed=true`.
- Why was a container replaced? Compare `docker inspect -f '{{index .Config.Labels "io.ranlab.spec"}}' <c>`
  across runs.
- Node exits immediately: `docker logs ranlab-<lab>-<node>` and
  `docker inspect -f '{{.State.ExitCode}} {{.State.Error}}' <c>`.
- Container's namespace from the host: `sudo nsenter -t $(docker inspect -f '{{.State.Pid}}' <c>) -n ip link`.
- Leftovers after a crash: `ranlab down <lab-name>` works without the lab file.

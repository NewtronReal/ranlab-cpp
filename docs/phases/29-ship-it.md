# Phase 29: Ship it (images, compose, release)

## What was built
- **`docker/api.Dockerfile`: the ranlab-api image.** It is built in four stages
  from one small base (`python:3.13-alpine`):
  1. **web:** `npm ci` and `vite build` produce `web/dist`;
  2. **init:** a static, musl-linked `ranlab-init`;
  3. **wheel:** the controller as a wheel, which carries the JSON Schemas;
  4. **the image:** the wheel installed with its `[api]` extras, plus tshark,
     `ranlab-init`, the UI, and an entrypoint. No Node, gcc or build tools are
     left in it.

  The API now serves the UI at `/` (`RANLAB_WEB_DIR`). The UI and the API share
  one origin: no proxy, no CORS.
- **`docker/netd.Dockerfile`: the ranlab-netd image.** It is built with
  g++/CMake on Alpine and runs as **uid 10001**. Its binary carries exactly four
  **file capabilities** (`setcap`).
  - A `test` stage builds and runs netd's unit tests **with musl**, the image's
    own C library.
- **`compose.yaml`.** It runs `netd` (host network and PID namespaces, the four
  caps, `cap_drop: ALL`) and `api` (the Docker socket, the netd socket volume,
  and the state directory). The API is published on **127.0.0.1 only**.
- **`compose.dry.yaml`.** An override that swaps netd for
  `scripts/fake-netd.py --dry-fabric` (it ships in the API image). With it,
  anyone can try the UI without root, and CI can gate the whole stack.
- **`.github/workflows/release.yml`.** On a tag `vX.Y.Z` (or `vX.Y.Z-rc.N`):
  1. check the tag against the source (`scripts/check-version.py`);
  2. build both images for **linux/amd64 and linux/arm64** (buildx + QEMU);
  3. push them to **GHCR** as `X.Y.Z`, `X.Y` and `latest` (no `latest` for
     pre-releases);
  4. publish a GitHub release with the compose files attached.
- **CI** has a new `images` job: `make images-test compose-gate`. Both targets
  are also part of `make all`.
- **Fixes the packaging exposed:**
  - netd now builds with musl;
  - tshark runs as `nobody` when the API is root;
  - SELinux detection works from inside a container.

## Concepts

### Multi-stage builds
Each `FROM` starts a new stage. `COPY --from=<stage>` takes only the files you
name from an earlier stage. The final image contains the last stage and nothing
else. That is why a 1 GB toolchain (Node, gcc, CMake) can produce a 20 MB netd
image.

The order of `COPY` lines matters for the **layer cache**. `package.json` and
`package-lock.json` are copied before the sources, so `npm ci` is cached until
the dependencies change, not on every code edit.

`--target test` builds a stage that the default build skips. Here, that is
netd's unit tests built against musl.

### File capabilities, the bounding set, and why netd refuses to start
Linux splits root's power into ~40 **capabilities**. netd needs four:
- `NET_ADMIN`: links, bridges, qdiscs;
- `SYS_ADMIN`: `setns` into a node's namespace;
- `SYS_PTRACE`: opening `/proc/<pid>/ns/net` of another user's process;
- `NET_RAW`: AF_PACKET capture.

A capability can live **on the file**. `setcap ...+ep` writes them into the
`security.capability` xattr. On `execve`, the kernel computes the new process's
sets:

```
permitted' = (file permitted ∩ bounding set) ∪ (inheritable stuff, unused here)
effective' = permitted'   (because of the "e" flag)
```

The **bounding set** is the ceiling for a process and all its children. Docker
sets it per container: a default list, minus `cap_drop`, plus `cap_add`. So:
- `cap_drop: ALL` + `cap_add: [the four]` makes the ceiling exactly those four.
- The non-root user (uid 10001) gets them **only through this one binary**. A
  shell in the container has none.

The kernel also has a safety rule for binaries whose file capabilities carry the
effective flag: **if it can't grant all of them, `execve` fails with `EPERM`**.
A program that expects its privileges then never runs without some of them. You
can see it:

```
$ docker run --rm ranlab-netd --version        # no cap_add
exec /usr/local/bin/ranlab-netd: operation not permitted
```

`scripts/images-test.sh` checks this, along with the uid and the exact
capability list.

**A note on xattrs and builders.** I expected `COPY --from` to drop the xattr,
and wrote that in a comment. A sabotage (setcap in the build stage, then `COPY`)
**survived**: BuildKit keeps it. The comment was corrected. `setcap` stays in the
final stage so that the image doesn't depend on the builder doing that. The
sabotage that matters (no `setcap` at all) is caught.

### The state directory must be at the same path inside and out
The API asks Docker to **bind-mount** two things into every node's container:
- the node's agent-socket directory;
- `ranlab-init`.

The Docker daemon resolves bind-mount sources **on the host**, not inside the
API's container. If the API ran in its container with state in
`/var/lib/ranlab`, but that path were a named volume, the daemon would look for
a host directory `/var/lib/ranlab/agents/...`. It would not find it, or it would
create an empty one.

The fix is to mount the host directory at **the same path** in the API container
(`${RANLAB_STATE_DIR}:${RANLAB_STATE_DIR}`). A path the API computes is then
valid in both places. The entrypoint:
- copies `ranlab-init` from the image into `$state/bin/`, where nodes can mount
  it;
- sets `RANLAB_DB` and `RANLAB_AGENT_DIR` under `$state`.

The gate checks the result end to end. A node's `/run/ranlab` mount comes from
`$state/agents/...`, and a container with the node's mounts connects to the
socket.

### SELinux, from inside a container
Under SELinux, a labeled container can't connect to a socket served by a
differently labeled process. So nodes run `label=disable` (Phase 19). The API
decided that by reading `/sys/fs/selinux/enforce`. **Docker hides selinuxfs
inside containers**, so in its own image the API concluded "SELinux off", and
its nodes couldn't see their sockets (`Permission denied`).

The better question is whether the Docker daemon labels containers:
`docker info` lists `name=selinux` in `SecurityOptions` exactly when it does.
That's the fallback now (cached). The gate's sabotage, removing the fallback,
fails at "node a sees its agent socket".

### Untrusted parsing next to a root-equivalent socket
The API container holds `/var/run/docker.sock`, and access to it is root on the
host. tshark parses **untrusted packets** with thousands of dissectors, which is
historically a rich source of CVEs. So, when the API is root, tshark is started
with `user=nobody, group=nogroup, extra_groups=[]`, via Python's
`subprocess.Popen(user=, group=, extra_groups=)`, which calls
`setgroups`/`setgid`/`setuid` in the child before `exec`.
- `extra_groups=[]` matters. The supplementary groups are how a process reaches
  group-owned sockets.
- Its temporary config directory is `chown`ed to nobody, so it can start there.

The existing user-namespace scenario test (`unshare -r`) then failed. **Root in a
user namespace is uid 0 there, but uid 65534 isn't mapped**, so `chown`/`setuid`
to it return `EINVAL`. In that namespace "root" is an ordinary user outside, so
tshark runs as it is.

### Same-origin UI
`StaticFiles(html=True)` is mounted at `/` **after** every API route. Starlette
tries routes in order, so `/api/...` and the WebSocket still match first, and
anything else falls through to the files. The UI routes with the URL hash
(`#/labs/x`), so the server only ever needs to serve `/` and `/assets/*`. There
is no "send index.html for every unknown path" rule to get wrong.

### compose overrides: `!reset` and `!override`
A second `-f` file **merges** into the first: maps merge key by key, and lists
append. To *remove* something, you need `!reset`. For example,
`cap_add: !reset []` and `pid: !reset null` let the dry netd drop the host
namespaces and capabilities. `!override` replaces a whole value instead of
merging into it; it is used for `build`. Both need Compose ≥ 2.24.

### Releases: one version, checked
The tag is the release's name. Three files also state the version: the
controller's `pyproject.toml`, its `__init__.py` (which `/health` reports), and
`web/package.json`.

`scripts/check-version.py` maps the semver tag to the PEP 440 spelling
(`1.2.3-rc.1` → `1.2.3rc1`) and refuses a release where any file disagrees.
At the end of Phase 29 the tree said `0.1.0.dev0`, so `v0.1.0` would be refused until Phase 30
bumps it. That is the point.

- **Multi-arch:** `docker/setup-qemu-action` registers QEMU binfmt handlers.
  buildx then runs the arm64 build steps in emulation on the amd64 runner, and
  pushes one **manifest list**, so `docker pull` picks the right architecture.
- **Image names must be lowercase.** GitHub owner names needn't be, so the
  workflow lowercases `NewtronReal` → `newtronreal`.
- **Least privilege per job:** only the image job gets `packages: write`, and
  only the release job gets `contents: write`.

## Problems hit
1. **netd didn't compile on musl.** The `msghdr.msg_controllen` and
   `cmsghdr.cmsg_len` types differ (glibc `size_t`, musl `socklen_t`), and musl's
   `CMSG_FIRSTHDR` can return null. `-Werror` turned both into errors. The fix:
   convert to `decltype(field)`, and null-check.
2. **The netd version came from `git describe`**, and image builds have no
   `.git`. Fixed with a `-DRANLAB_VERSION=` override (a build arg).
3. **SELinux denied the bind-mounted `fake-netd.py`.** It now ships in the image.
4. **The dry netd showed "unhealthy"** because it inherited the API image's HTTP
   `HEALTHCHECK`. It has its own healthcheck now (the socket exists).
5. **The gate couldn't clean its state directory.** The files belong to the
   container's root, and a labeled helper container can't touch `/tmp` under
   SELinux. The helpers now run with `label=disable`.
6. **Nodes couldn't see their agent sockets** (SELinux from inside a container,
   see above).
7. **The `unshare -r` scenario broke** on the tshark privilege drop (see above).
8. **Compose would have tried to pull** the dry netd's image from GHCR, because
   a service without `build` is pulled first. The dry netd builds the API
   Dockerfile instead (cached), and the gate uses a local registry name
   (`ranlab-gate/...`), so gate tags never look like GHCR's.
9. **A wrong belief in a comment** (that `COPY --from` drops xattrs), found by a
   sabotage that survived.

## Sabotage checks
| Sabotage | Caught by |
|---|---|
| No `setcap` in the netd image | `images-test`: "file capabilities: got ''" |
| `setcap` in the build stage, then `COPY --from` | **survived** (BuildKit keeps xattrs); the comment was corrected |
| Entrypoint doesn't set `RANLAB_AGENT_DIR` | compose gate: agent dir mount under `/tmp/ranlab-0/...` |
| No daemon fallback for SELinux | compose gate: node can't see its socket |
| tshark drop keeps root's supplementary groups | `test_as_root_tshark_runs_as_nobody_without_groups` |
| Privilege drop attempted in `unshare -r` (before the fix) | `test_fabric_scenario` (EINVAL) |

## Gates
- **`make compose-gate`** (root-free; ~40 s once images are cached). It runs
  `docker compose up --build --wait` with the dry override, then checks:
  - the UI's `index.html` and script are served by the API;
  - `/health` (Docker and netd ok);
  - a lab deploys, and netd reports every port;
  - a node's agent directory comes from the host state path, and a container
    like the node connects to the socket;
  - packets come from the capture ring across the netd socket (fd passing
    between two containers);
  - a **tshark decode** works in the image, as nobody;
  - the lab destroys cleanly.

  Afterwards everything is removed (also on failure, checked by the
  sabotages).
- **`make images-test`**: netd unit tests on musl; uid 10001; the exact four
  capabilities; `EPERM` without `cap_add`.
- **Not run here:** the real netd under compose (host network, the four
  capabilities). That grants root-level network powers on this machine, which is
  yours to decide; see the handover list. The release workflow runs only on
  GitHub.

## Debugging
- **`exec ... ranlab-netd: operation not permitted`:** the container lacks one
  of the four capabilities in its bounding set. Check `cap_add`, and that
  `security_opt: no-new-privileges` isn't set (it disables file capabilities).
- **netd starts but `setns` fails (`EPERM`):** AppArmor's `docker-default`
  profile or SELinux confinement. compose sets `apparmor=unconfined` and
  `label=disable` for it.
- **Nodes log that the SDK can't connect:**
  - Is `RANLAB_STATE_DIR` an absolute host path, mounted at the same path?
  - `docker inspect <node>`: the `/run/ranlab` mount source should be under
    `$RANLAB_STATE_DIR/agents/`.
  - On SELinux hosts, the node's `SecurityOpt` should be `label=disable`.
- **The UI is 404 at `/`:** `RANLAB_WEB_DIR` isn't set, or `web/dist` wasn't
  built into the image.
- **Release refused at "tag matches the source":** bump
  `controller/pyproject.toml`, `__init__.py` and `web/package.json` together;
  the script prints the files that disagree.
- **arm64 image build is slow in CI:** that is QEMU emulation. Native arm64
  runners or cross-compiling would fix it, at the cost of complexity.

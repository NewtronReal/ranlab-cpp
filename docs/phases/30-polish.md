# Phase 30: Polish (end-to-end check of runtime changes, architecture, demo, 0.5.0)

## What was built
- **The runtime-change gate through the API's own code.**
  `controller/tests/netd_scenario.py` (it runs under `unshare -rn` with the
  real netd) now drives `LabService.patch_link`, the code behind
  `PATCH /links/{link}`, through:
  - c moved to VLAN 100 and back;
  - b down and up;
  - +30 ms on b and then none.

  Ping breaks and recovers each time, c keeps its interface (same ifindex),
  the same PATCH twice changes nothing, and a reconcile afterwards has nothing
  to do.
- **`docs/ARCHITECTURE.md`.** The system as built: processes, the deploy, PATCH,
  capture and event flows (with diagrams), the trust boundaries, what survives
  a restart, and which test covers which level. Every claim points to a file.
- **`docs/media/demo.gif`**, recorded by **`scripts/demo-capture.sh`**. The
  script runs the shipped images with the dry fabric, uploads the demo packages,
  deploys fh-smoke, screenshots six views with headless Chromium, and joins
  them with ffmpeg. It removes everything it started.
- **A topology fix the GIF exposed.** Parallel links (a node with two links to
  one switch) drew on top of each other, with unreadable labels. Each port now
  has its own handle.
- **Version 0.5.0** in all three places, and **`CHANGELOG.md`**.
  `scripts/check-version.py v0.5.0` passes.
- **README:** the GIF, and a current status line.

## Concepts

### Why test the API path when the netd path is tested
Phase 28's netd test proves that netd's requests work. The scenario proves
the **composition**: the patch applied to the stored lab, re-validated,
turned into `ensure_port`/`ensure_impairment` arguments by `reconcile`,
sent over the real socket, and the result reported. Each layer had unit tests
with fakes. A fake can agree with a wrong assumption, but the kernel can't.

The final "reconcile finds nothing to do" check is the strongest. The
API's view of the lab and the kernel's state ended the same as the lab file.

### React Flow handles
An edge connects a *source handle* on one node to a *target handle* on another.
With one handle per side, every link between the same pair started and ended at
the same two points, so the curves coincided and the labels (drawn at the
curve's midpoint) piled up.

The fix is in the pure function `toGraph`:
- node handles are `port-<i>`, one per port, at `top = (i+1)/(n+1)`;
- switch handles are `<side>-<i>`, ordered by the far node's row and port, so
  the curves fan out instead of crossing.

`TopologyView` only renders what `toGraph` decided. The test checks that every
handle an edge names exists on its node: React Flow silently drops an edge
whose handle is missing.

### Documentation that stays true
The architecture doc was written by reading the code, not from memory. Three
phase references in it (and in the Phase 28 guide) were wrong on the first
draft and were checked against `docs/phases/` and `git log -S`. Two
trust-boundary rows were made exact, using `MAX_PAYLOAD`, `MAX_PENDING` and
`archive.py`. A doc that cites file names can be checked; one that says "the
system is secure" can't.

### A changelog and semver
- 0.x says the API may still change.
- **MAJOR** breaks users, **MINOR** adds features, **PATCH** fixes.
- A pre-release (`0.6.0-rc.1`) is published as a GitHub pre-release and never
  gets the `latest` image tag.
- The changelog is written for users: what they can do now, and its known
  limits (no auth, root e2e only in CI).

## Problems hit
1. **The topology overlap** (above), invisible in the unit tests and seen only
   in the GIF.
2. **Trunk labels were clipped** between the switch and a right-hand node.
   The column width went from 360 to 460 px.
3. **Wrong phase numbers in docs** (the own-namespace refusal is Phase 12 code,
   not Phase 8; the bridge VLAN messages are Phase 9, not 6).
4. **The old scratch directory was gone.** Temporary files now go under
   `build/` (git-ignored), and the capture script keeps its frames in
   `build/demo-frames` for review.

## Sabotage checks
| Sabotage | Caught by |
|---|---|
| Every link arrives at switch handle 0 | `graph.test.ts` "parallel links … own handles" |
| (Phase 28/29 sabotages re-run implicitly: `make all` green, gates green) | |

## Gates
- `make all`: lint, schemas, netd (43), controller (249, including the scenario
  with the PATCH round trip), SDKs, init, web (38 plus the live gate's 5),
  netd image checks, and the compose gate. All green.
- The GIF frames were looked at one by one. The topology, GM, DU (locked,
  clockClass 6), traffic and packages views all show live data.

## Handover: what only you can do
These need root on your machine, your GitHub account, or a decision that is
yours.
1. **Root end to end:** `sudo ./scripts/preflight.sh`, then `make e2e`.
2. **Real netd locally:**
   `sudo setcap cap_net_admin,cap_sys_admin,cap_sys_ptrace,cap_net_raw+ep build/netd-release/ranlab-netd`,
   or `docker compose up -d --build`. Either one gives netd those powers on
   your host network (it only touches `rl*`/`rlbr-*`).
3. **Optional:** `sudo dnf install glibc-static` (a static `ranlab-init` without
   Docker).
4. **CI:** install `gh`, run `gh auth login`, push, and watch the Actions run.
   CI has never been observed: the `web`, `images`, `e2e` and `fabric` jobs
   may need small fixes on GitHub's runners (tshark install, AppArmor userns,
   Compose version).
5. **Releases:**
   - tag `v0.1.0` at the Phase 13 gate once CI e2e is green (PLAN);
   - then `git tag -s v0.5.0 -m "ranlab 0.5.0" && git push origin v0.5.0`,
     which publishes the images to GHCR and makes a GitHub release;
   - make the GHCR packages public if the repo is public.
6. **Repository settings:** branch protection on `main` (require CI and DCO).
   Decide whether the repo goes public, and whether to switch commits to your
   GitHub no-reply email.
7. **Know the trade-offs:**
   - Nodes run `label=disable` on SELinux hosts, so they can reach their agent
     sockets.
   - The API has no authentication.
   - "ranlab" is still a working name (README).

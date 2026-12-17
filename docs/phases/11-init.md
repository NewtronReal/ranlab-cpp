# Phase 11: ranlab-init, a tiny PID 1 in C

## What was built
- `init/ranlab-init.c`: about 300 lines of C, libc only. It waits for the node's lab
  interfaces, then starts the node's command and supervises it.
- `init/Dockerfile`: builds a static, musl-linked binary (67 KB) in Alpine and
  exports just the file. `make init-static`.
- `make init` (host build; static when libc.a exists, else dynamic) and
  `make init-test`: 9 tests in user, network and PID namespaces. CI runs them.

## Concepts
- **Why wait?** Docker starts the container first; netd adds `fh0` afterwards (it needs
  the PID). A DU that starts before `fh0` exists fails or binds the wrong interface.
  `ranlab-init -w fh0 -- du-app` makes the order explicit.
- **What "ready" means here:** the interface exists *and* is administratively UP
  (`SIOCGIFFLAGS` ioctl, `IFF_UP`). netd brings it up as the last step of making a port.
- **PID 1 is special.** (1) The kernel does not apply a signal's default action to
  PID 1, so a program without a SIGTERM handler ignores `docker stop`, and Docker
  SIGKILLs it after 10 s. Measured: 10.1 s (exit 137) without ranlab-init, 0.08 s
  (exit 143) with it. (2) Orphaned processes are reparented to PID 1, which must
  `wait()` for them, or they stay as zombies.
- **Signals without handlers.** All interesting signals are blocked with
  `sigprocmask` and collected with `sigwaitinfo`/`sigtimedwait`. No handler code runs
  asynchronously, so no async-signal-safety rules apply, and there's no window
  between "check" and "sleep" where a signal could be lost. The child unblocks them
  before `execvp`, because blocked masks are inherited across `exec`.
- **Signals don't queue.** Three children exiting at once may deliver one SIGCHLD,
  so the reaper loops `waitpid(-1, WNOHANG)` until there is nothing left.
- **Subreaper.** When not PID 1, `prctl(PR_SET_CHILD_SUBREAPER)` makes orphans come to
  us anyway.
- **Static linking.** A static binary carries its C library inside, so it runs in any
  image. glibc's static build needs `libc.a` (Fedora: `glibc-static`; Ubuntu ships
  it). musl is designed for static linking, hence the Alpine build container.
- **`fork` + `execvp`** vs Python's `subprocess.Popen`: Popen does exactly this
  underneath. On `exec` failure, the child exits 127 (not found) or 126 (cannot run),
  the same convention as shells.

## Problems hit
- No static glibc on the Fedora host. Solved with a container build instead of a
  host package (no sudo needed).
- Making sure tests can fail: the zombie test was checked against a PID 1 that does
  not reap (Python's `subprocess.run`): it reports `zombies=1`, so the test detects
  the bug it is for.

## Debugging
- Container stuck in "waiting for interface fh0": `docker logs <c>`; is netd running,
  and did it create the port (`ip link | grep rl`)? Inside: `nsenter -t <pid> -n ip link`.
- Container needs 10 s to stop: its entrypoint isn't ranlab-init (or another init);
  `docker inspect -f '{{.Path}} {{.Args}}' <c>`.
- Zombies: `ps -eo pid,ppid,stat,comm | awk '$3 ~ /Z/'`. The PPID column shows who
  failed to reap.
- "cannot run X: No such file or directory" with exit 127: but the file exists? A
  dynamic binary whose interpreter (`/lib/ld-linux...`) is missing in the image
  reports ENOENT too. `file X` shows "dynamically linked, interpreter ...".
- Trace signals: `strace -f -e trace=signal,wait4,kill -p <pid>`.

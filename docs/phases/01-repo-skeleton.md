# Phase 1: repo skeleton

## What was built
`LICENSE` (Apache-2.0), `CONTRIBUTING.md` (DCO rules), `.gitignore`, `Makefile`, and the
first commits. The original Go entry point is preserved in the Go repository; the
current entry points are `controller/` (Python) and `netd/` (C++).

## Concepts
- **Apache-2.0 vs MIT.** Both are permissive. Apache-2.0 adds an explicit patent grant
  and a patent-retaliation clause, which companies prefer.
- **DCO.** `git commit -s` adds `Signed-off-by:`, certifying you may contribute the
  change. A lighter alternative to a CLA. `scripts/check-dco.sh` enforces it in CI.
- **Make as a task runner.** `make all` is the single command CI and humans run.
  `.PHONY` marks targets that are commands, not files.
- **Git flow used here.** A branch per phase, small signed-off commits, fast-forward
  merges into `main`, tags at milestones.

## Debugging
- `make help` lists targets. `make -n all` prints what would run without running it.
- `git log --format='%h %an %(trailers:key=Signed-off-by,valueonly)'` shows sign-offs.
- "not something we can merge": the branch name does not exist (deleted, typo, or you
  need `origin/<branch>`).

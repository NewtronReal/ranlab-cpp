# Phase 15: SQLite store and the event bus

## What was built
- `ranlab_controller/store/sqlite.py`: `Database` (WAL, migrations through
  `PRAGMA user_version`), `SqliteLabStore` (the `LabStore` interface from Phase 14),
  and `EventLog` (append-only, increasing `seq`, trimmed to the newest 100 000).
- `ranlab_controller/api/events.py`: `EventBus` (persist, then fan out in `seq` order
  to asyncio subscribers with bounded queues) and `EventFilter`.
- `LabService` publishes `lab.status` on every status change and `node.status` on
  deploy/destroy; `recover()` marks labs caught mid-operation by a restart as failed.
- `GET /api/v1/events?after=&lab=&topic=&limit=`; `ranlab serve --db PATH`
  (default `$RANLAB_DB` or `~/.local/state/ranlab/ranlab.db`).
- `ranlab_controller/state.py`: `LabStatus`/`StoredLab`, moved out of the API so the
  store can use them without an import cycle.
- 13 new tests, including a restart test and a concurrency test.

## Concepts
- **Embedded database.** SQLite is a library, not a server: the database is one file,
  with real transactions. Right for one process; a cluster would need PostgreSQL.
- **WAL mode** (`journal_mode=WAL`): writes go to a log first, so readers never block
  the writer and a crash mid-write leaves the old data intact.
- **Migrations.** The schema version is an integer in the file header
  (`user_version`). Each migration upgrades one version; all missing steps run in *one*
  transaction. A test makes the second statement of a migration fail and checks that the
  first was rolled back too. Never edit a shipped migration; append a new one. A file
  from a *newer* ranlab is refused, not guessed at.
- **Why `executescript` isn't used:** it commits any open transaction first, which
  would break the all-or-nothing migration. Statements are split and run one by one.
- **`seq` is the event's identity.** `INTEGER PRIMARY KEY AUTOINCREMENT` never reuses a
  number, even after old events are trimmed, so "after seq N" always means the same thing.
- **Ordering across threads.** Deploys publish from worker threads. Append (assigns
  `seq`) and hand-off happen under one lock. Measured: without the lock, ~60 of 1600
  events arrived out of order per run; with it, 0. Out-of-order delivery would break
  resume ("I saw 6, give me what's after 6" would skip 5).
- **Threads → event loop.** `loop.call_soon_threadsafe(fn, ev)` is the only safe way for
  a worker thread to touch asyncio objects (like a `Queue`) owned by the loop.
- **Backpressure.** A slow subscriber's bounded queue fills up; instead of blocking the
  publisher (and every deploy), the subscriber is cut off with a `None` marker. It then
  reconnects and replays from the log. That's **at-least-once** delivery: duplicates are
  possible, losses aren't, and clients dedupe by `seq`.
- **Crash recovery.** A lab stored as `deploying` after a restart is a lie: nothing will
  finish that deploy. `recover()` marks it `failed` with a reason. Deploy/destroy are
  idempotent, so retrying is safe.

## Problems hit
- An import cycle (store → api.service → api → ... → store) appeared once the store
  needed `StoredLab`. Shared vocabulary moved to `state.py`.
- ruff B008 flagged `Query(...)` as a default value; switched to FastAPI's
  `Annotated[int, Query(...)] = 0` style.

## Debugging
- Look inside: `sqlite3 ~/.local/state/ranlab/ranlab.db 'select seq, topic, lab, data from events order by seq desc limit 20'`.
- Schema version: `sqlite3 <db> 'pragma user_version'`.
- Events over HTTP: `curl 'localhost:8080/api/v1/events?lab=<lab>&after=0'`.
- A lab stuck in `failed` with "interrupted": the API restarted mid-operation; deploy or
  destroy again.
- "newer than this ranlab": the DB was written by a newer version; upgrade, or point
  `--db` at another file.
- Fresh start: stop the API and delete the DB file (and its `-wal`/`-shm` files).

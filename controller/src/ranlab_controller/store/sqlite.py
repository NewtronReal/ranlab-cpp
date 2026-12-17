"""SQLite storage for labs and the event log.

Why SQLite: one file, no server, transactions, and the standard library has
it. ranlab-api is a single process, which is SQLite's sweet spot.

Migrations: the schema version lives in ``PRAGMA user_version`` (an integer
SQLite stores in the file header). ``MIGRATIONS[i]`` upgrades version i to
i+1; on open, every missing step runs in one transaction, so a file is never
left half-migrated. Never edit a released migration; append a new one.

Threads: ranlab-api calls the store from its thread pool. One connection,
guarded by a lock, is simple and plenty fast for this load.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..lab.models import Lab
from ..state import LabStatus, StoredLab

MIGRATIONS: list[str] = [
    # 0 -> 1: labs and events
    """
    CREATE TABLE labs (
        name       TEXT PRIMARY KEY,
        definition TEXT NOT NULL,          -- the lab as JSON, defaults filled in
        status     TEXT NOT NULL,
        error      TEXT,
        updated    TEXT NOT NULL            -- ISO 8601, UTC
    );
    CREATE TABLE events (
        seq   INTEGER PRIMARY KEY AUTOINCREMENT,  -- never reused, even after deletes
        ts    TEXT NOT NULL,
        topic TEXT NOT NULL,
        lab   TEXT,
        node  TEXT,
        data  TEXT NOT NULL                 -- JSON object
    );
    CREATE INDEX events_lab_seq ON events (lab, seq);
    """,
    # 1 -> 2: imported packages (the files live in the package directory, by sha256)
    """
    CREATE TABLE packages (
        name     TEXT NOT NULL,
        version  TEXT NOT NULL,
        sha256   TEXT NOT NULL,
        kind     TEXT NOT NULL,
        manifest TEXT NOT NULL,            -- node.json as JSON
        imported TEXT NOT NULL,
        PRIMARY KEY (name, version)
    );
    """,
]


def default_db_path() -> Path:
    """$RANLAB_DB, else $XDG_STATE_HOME/ranlab/ranlab.db (~/.local/state/...)."""
    if os.environ.get("RANLAB_DB"):
        return Path(os.environ["RANLAB_DB"])
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "ranlab" / "ranlab.db"


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        # isolation_level=None: no implicit transactions; we BEGIN explicitly.
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        # WAL: readers don't block the writer and vice versa; survives crashes.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.migrate()

    @property
    def version(self) -> int:
        return int(self.conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        with self.lock:
            current = self.version
            if current > len(MIGRATIONS):
                raise RuntimeError(
                    f"{self.path} has schema version {current}, newer than this ranlab "
                    f"({len(MIGRATIONS)}); upgrade ranlab or use another database"
                )
            if current == len(MIGRATIONS):
                return
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for i in range(current, len(MIGRATIONS)):
                    for stmt in _statements(MIGRATIONS[i]):
                        self.conn.execute(stmt)
                # PRAGMA can't take a bound parameter; the value is our own integer.
                self.conn.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def close(self) -> None:
        self.conn.close()


def _statements(script: str) -> list[str]:
    # executescript() would COMMIT our transaction; split instead. Our migrations
    # contain no semicolons inside strings or triggers.
    return [s.strip() for s in script.split(";") if s.strip()]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SqliteLabStore:
    """LabStore on SQLite (see api.service.LabStore)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, name: str) -> StoredLab | None:
        with self._db.lock:
            row = self._db.conn.execute("SELECT * FROM labs WHERE name = ?", (name,)).fetchone()
        return _to_stored(row) if row else None

    def put(self, stored: StoredLab) -> None:
        definition = json.dumps(stored.lab.model_dump(by_alias=True, exclude_none=True))
        with self._db.lock:
            self._db.conn.execute(
                "INSERT INTO labs (name, definition, status, error, updated) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET "
                "definition = excluded.definition, status = excluded.status, "
                "error = excluded.error, updated = excluded.updated",
                (
                    stored.lab.name,
                    definition,
                    str(stored.status),
                    stored.error,
                    stored.updated.isoformat(),
                ),
            )

    def delete(self, name: str) -> None:
        with self._db.lock:
            self._db.conn.execute("DELETE FROM labs WHERE name = ?", (name,))

    def all(self) -> list[StoredLab]:
        with self._db.lock:
            rows = self._db.conn.execute("SELECT * FROM labs ORDER BY name").fetchall()
        return [_to_stored(r) for r in rows]


def _to_stored(row: sqlite3.Row) -> StoredLab:
    return StoredLab(
        lab=Lab.model_validate_json(row["definition"]),
        status=LabStatus(row["status"]),
        error=row["error"],
        updated=datetime.fromisoformat(row["updated"]),
    )


@dataclass(frozen=True)
class Event:
    """The README's event envelope."""

    seq: int
    ts: str
    topic: str
    lab: str | None
    node: str | None
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "topic": self.topic,
            "lab": self.lab,
            "node": self.node,
            "data": self.data,
        }


class EventLog:
    """Append-only events with increasing ``seq``, trimmed to the newest ``keep``."""

    def __init__(self, db: Database, keep: int = 100_000) -> None:
        self._db = db
        self._keep = keep
        self._since_trim = 0

    def append(self, topic: str, lab: str | None, node: str | None, data: dict[str, Any]) -> Event:
        ts = _now()
        with self._db.lock:
            cur = self._db.conn.execute(
                "INSERT INTO events (ts, topic, lab, node, data) VALUES (?, ?, ?, ?, ?)",
                (ts, topic, lab, node, json.dumps(data, separators=(",", ":"))),
            )
            seq = int(cur.lastrowid or 0)
            self._since_trim += 1
            if self._since_trim >= 1000:
                self._since_trim = 0
                self._db.conn.execute("DELETE FROM events WHERE seq <= ?", (seq - self._keep,))
        return Event(seq, ts, topic, lab, node, data)

    def after(
        self,
        seq: int,
        *,
        lab: str | None = None,
        node: str | None = None,
        topics: list[str] | None = None,
        limit: int = 1000,
        newest: bool = False,
    ) -> list[Event]:
        """Events with seq > ``seq``, oldest first, optionally filtered.

        ``newest`` picks the *last* ``limit`` matches instead of the first (still
        returned oldest first): "what happened recently", for a view that opens
        on a busy node without paging through its whole history.
        """
        sql = "SELECT * FROM events WHERE seq > ?"
        args: list[Any] = [seq]
        if lab is not None:
            sql += " AND lab = ?"
            args.append(lab)
        if node is not None:
            sql += " AND node = ?"
            args.append(node)
        if topics:
            sql += f" AND topic IN ({','.join('?' * len(topics))})"
            args += topics
        sql += f" ORDER BY seq {'DESC' if newest else ''} LIMIT ?"
        args.append(limit)
        with self._db.lock:
            rows = self._db.conn.execute(sql, args).fetchall()
        if newest:
            rows.reverse()
        return [
            Event(r["seq"], r["ts"], r["topic"], r["lab"], r["node"], json.loads(r["data"]))
            for r in rows
        ]

    def first_seq(self) -> int | None:
        """The oldest seq still stored (older ones were trimmed), or None if empty."""
        with self._db.lock:
            row = self._db.conn.execute("SELECT min(seq) FROM events").fetchone()
        return None if row[0] is None else int(row[0])

    def last_seq(self) -> int:
        with self._db.lock:
            row = self._db.conn.execute("SELECT max(seq) FROM events").fetchone()
        return int(row[0] or 0)

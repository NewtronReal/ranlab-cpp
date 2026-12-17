"""SQLite store, event log, migrations, and persistence across restarts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeNetd, FakeRuntime
from ranlab_controller.api import LabService
from ranlab_controller.api.events import EventBus
from ranlab_controller.lab import parse
from ranlab_controller.state import LabStatus, StoredLab
from ranlab_controller.store import Database, EventLog, SqliteLabStore, sqlite

ROOT = Path(__file__).resolve().parents[2]
LAB = parse((ROOT / "examples/labs/two-node-vlan.json").read_bytes())


def test_new_database_is_migrated_and_reopening_is_a_no_op(tmp_path):
    path = tmp_path / "r.db"
    assert Database(path).version == len(sqlite.MIGRATIONS)
    db = Database(path)
    assert db.version == len(sqlite.MIGRATIONS)
    tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"labs", "events"} <= tables


def test_failed_migration_rolls_back_completely(tmp_path, monkeypatch):
    path = tmp_path / "r.db"
    Database(path).close()
    bad = "CREATE TABLE extra (x INTEGER); CREATE TABLE labs (oops TEXT)"  # 2nd fails
    monkeypatch.setattr(sqlite, "MIGRATIONS", [*sqlite.MIGRATIONS, bad])
    with pytest.raises(Exception, match="already exists"):
        Database(path)
    monkeypatch.undo()
    db = Database(path)
    assert db.version == len(sqlite.MIGRATIONS)  # not bumped by the failed one
    tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "extra" not in tables  # the first statement of the bad migration was undone too


def test_newer_database_is_refused(tmp_path):
    db = Database(tmp_path / "r.db")
    db.conn.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="newer than this ranlab"):
        Database(tmp_path / "r.db")


def test_lab_store_round_trip_and_upsert(tmp_path):
    store = SqliteLabStore(Database(tmp_path / "r.db"))
    store.put(StoredLab(lab=LAB))
    got = store.get("two-node-vlan")
    assert got is not None and got.lab == LAB and got.status == LabStatus.DEFINED
    got.status, got.error = LabStatus.FAILED, "boom"
    store.put(got)
    again = store.get("two-node-vlan")
    assert again is not None and (again.status, again.error) == (LabStatus.FAILED, "boom")
    assert [s.lab.name for s in store.all()] == ["two-node-vlan"]
    store.delete("two-node-vlan")
    assert store.get("two-node-vlan") is None and store.all() == []


def test_event_log_order_filters_and_limit():
    log = EventLog(Database(":memory:"))
    log.append("lab.status", "a", None, {"status": "defined"})
    log.append("node.status", "a", "n1", {"state": "running"})
    log.append("lab.status", "b", None, {"status": "defined"})
    assert [e.seq for e in log.after(0)] == [1, 2, 3]
    assert [e.seq for e in log.after(1)] == [2, 3]
    assert [e.seq for e in log.after(0, lab="a")] == [1, 2]
    assert [e.seq for e in log.after(0, topics=["node.status"])] == [2]
    assert [e.seq for e in log.after(0, limit=2)] == [1, 2]
    assert log.after(0)[1].data == {"state": "running"} and log.last_seq() == 3
    assert [e.seq for e in log.after(0, node="n1")] == [2]
    assert [e.seq for e in log.after(0, lab="b", node="n1")] == []


def test_event_log_newest_picks_the_tail_oldest_first():
    log = EventLog(Database(":memory:"))
    for i in range(10):
        log.append("node.metric", "a", "n1" if i % 2 else "n2", {"i": i})
    assert [e.seq for e in log.after(0, limit=3, newest=True)] == [8, 9, 10]
    assert [e.data["i"] for e in log.after(0, node="n1", limit=2, newest=True)] == [7, 9]
    assert [e.seq for e in log.after(8, limit=5, newest=True)] == [9, 10]  # after still applies


def test_trimming_keeps_newest_and_never_reuses_seq():
    log = EventLog(Database(":memory:"), keep=10)
    for i in range(1000):
        log.append("t", None, None, {"i": i})
    left = log.after(0, limit=1000)
    assert [e.seq for e in left] == list(range(991, 1001))
    assert log.append("t", None, None, {}).seq == 1001  # AUTOINCREMENT: no reuse


def _service(db: Database, rt: FakeRuntime, nd: FakeNetd) -> tuple[LabService, EventLog]:
    log = EventLog(db)
    return LabService(SqliteLabStore(db), lambda: rt, nd.session, events=EventBus(log)), log


def test_labs_and_events_survive_a_restart(tmp_path):
    path = tmp_path / "r.db"
    rt, nd = FakeRuntime(), FakeNetd()
    service, log = _service(Database(path), rt, nd)
    service.create(LAB)
    service.deploy("two-node-vlan")
    before = [
        (e.seq, e.topic, e.node, e.data.get("status") or e.data.get("state")) for e in log.after(0)
    ]
    assert before[0] == (1, "lab.status", None, "defined")
    assert before[1][1:] == ("lab.status", None, "deploying")
    assert [b[3] for b in before if b[1] == "node.status"] == ["running"] * 3
    assert before[-1][1:] == ("lab.status", None, "deployed")

    # "Restart": a new Database, store, log and service on the same file.
    service2, log2 = _service(Database(path), rt, nd)
    assert service2.get("two-node-vlan").status == LabStatus.DEPLOYED
    assert [(e.seq, e.topic) for e in log2.after(0)] == [(b[0], b[1]) for b in before]
    service2.destroy("two-node-vlan")
    assert log2.after(before[-1][0])[0].seq == before[-1][0] + 1  # seq continues


def test_recover_marks_interrupted_labs_failed(tmp_path):
    db = Database(tmp_path / "r.db")
    store = SqliteLabStore(db)
    store.put(StoredLab(lab=LAB, status=LabStatus.DEPLOYING))
    service, log = _service(db, FakeRuntime(), FakeNetd())
    assert service.recover() == ["two-node-vlan"]
    lab = service.get("two-node-vlan")
    assert lab.status == LabStatus.FAILED and "restarted while deploying" in (lab.error or "")
    assert json.dumps(log.after(0)[-1].data).count("failed") == 1
    assert service.recover() == []  # nothing left to fix

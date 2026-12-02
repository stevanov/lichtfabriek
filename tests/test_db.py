"""Tests for kubusd SQLite persistence (V3, V13, V16)."""

import glob
import os
import shutil
import sqlite3
import threading

import pytest

from kubusd import db as dbmod
from kubusd.db import DB
from shared import schema

STEPS = schema.canonical_steps(
    [{"duration_s": 3, "cubes": {"0": {"primitive": "rainbow", "params": {}}}}])


def test_pattern_roundtrip_and_clear(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    assert db.persistent
    assert db.get_active_pattern() is None
    db.set_active_pattern("p1", "h1", STEPS)
    assert db.get_active_pattern() == {
        "pattern_id": "p1", "pattern_hash": "h1", "steps": STEPS}
    db.set_active_pattern("p2", "h2", STEPS)
    assert db.get_active_pattern()["pattern_id"] == "p2"
    db.clear_active_pattern()
    assert db.get_active_pattern() is None
    db.close()
    # and it is all still there after a restart
    db = DB(str(tmp_path / "k.db"))
    db.set_active_pattern("p3", "h3", STEPS)
    db.close()
    assert DB(str(tmp_path / "k.db")).get_active_pattern()["pattern_id"] == "p3"


def test_pattern_history_is_bounded(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    for i in range(dbmod.PATTERN_HISTORY * 3):
        db.set_active_pattern(f"p{i}", "h", STEPS)
    rows = db.conn.execute("SELECT COUNT(*), SUM(active) FROM patterns").fetchone()
    assert rows[0] <= dbmod.PATTERN_HISTORY + 1 and rows[1] == 1
    assert db.get_active_pattern()["pattern_id"] == f"p{dbmod.PATTERN_HISTORY * 3 - 1}"


def test_counters_are_per_topic(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    assert db.get_counters() == {}
    db.set_counter("a/pattern/set", 11)
    db.set_counter("a/sign/set", 5)
    db.set_counter("a/pattern/set", 2**62)
    assert db.get_counters() == {"a/pattern/set": 2**62, "a/sign/set": 5}
    assert db.reset_counters() == 2
    assert db.get_counters() == {}


def test_kv(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    assert db.kv_get("x") is None
    db.kv_set("x", "1")
    db.kv_set("x", "2")
    assert db.kv_get("x") == "2"
    db.kv_set("x", None)
    assert db.kv_get("x") is None


def test_audit_is_a_ring_buffer(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "AUDIT_RING_SIZE", 50)
    db = DB(str(tmp_path / "k.db"))
    for i in range(130):
        db.audit("topic", "drop", str(i))
    rows = [r[0] for r in db.conn.execute("SELECT detail FROM audit ORDER BY id")]
    assert rows == [str(i) for i in range(80, 130)]
    db.audit("topic", "drop", "x" * 5000)   # a huge reason is cut, not stored whole
    assert len(db.conn.execute(
        "SELECT detail FROM audit ORDER BY id DESC").fetchone()[0]) == 500


def test_transaction_is_all_or_nothing(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    db.set_counter("t", 1)
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.set_active_pattern("p1", "h1", STEPS)
            db.set_counter("t", 2)
            db.audit("t", "apply", "p1")
            raise RuntimeError("power cut")
    assert db.get_active_pattern() is None
    assert db.get_counters() == {"t": 1}
    assert db.conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
    # and the database is usable afterwards
    with db.transaction():
        db.set_counter("t", 3)
        with db.transaction():          # nested: still one commit
            db.kv_set("k", "v")
    assert db.get_counters() == {"t": 3} and db.kv_get("k") == "v"


def test_concurrent_writers(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    errors = []

    def work(n):
        try:
            for i in range(100):
                with db.transaction():
                    db.set_counter(f"topic{n}", i)
                    db.audit(f"topic{n}", "apply", str(i))
                db.get_counters()
                db.kv_get("x")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert db.get_counters() == {f"topic{n}": 99 for n in range(4)}
    assert db.conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 400


def test_wal_and_full_sync(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    assert db.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert db.conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL


# ---- corruption and other trouble (V3: the lights come first) ----

def test_garbage_file_is_moved_aside(tmp_path):
    path = tmp_path / "k.db"
    path.write_bytes(b"this is not a sqlite file at all" * 100)
    db = DB(str(path))
    assert db.persistent and db.get_active_pattern() is None
    db.set_active_pattern("p1", "h1", STEPS)
    db.close()
    assert len(list(tmp_path.glob("k.db.corrupt-*"))) == 1
    assert DB(str(path)).get_active_pattern()["pattern_id"] == "p1"


def test_corrupt_database_with_a_surviving_wal(tmp_path):
    """Power cut plus SD corruption of the main file: the stale WAL used to
    be replayed into the recreated database."""
    live, crash = tmp_path / "live", tmp_path / "crash"
    live.mkdir()
    crash.mkdir()
    db = DB(str(live / "k.db"))
    for i in range(400):
        db.audit("t", "apply", "x" * 300)
    db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.set_counter("t", 4242)                     # fresh frames in the WAL
    db.audit("t", "apply", "after the checkpoint")
    for f in glob.glob(str(live / "k.db*")):      # the power cut
        shutil.copy(f, crash)
    db.close()
    assert (crash / "k.db-wal").exists()
    with open(crash / "k.db", "r+b") as fh:       # the corruption
        fh.seek(4096 * 6)
        fh.write(os.urandom(4096 * 12))

    db = DB(str(crash / "k.db"))
    assert db.persistent
    assert db.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.get_counters() == {}, "a fresh database, not a patched-up one"
    db.set_counter("t", 1)
    db.close()
    assert list(crash.glob("k.db.corrupt-*")), "the corrupt file is kept for inspection"
    db = DB(str(crash / "k.db"))
    assert db.get_counters() == {"t": 1}


def test_only_a_few_corrupt_copies_are_kept(tmp_path):
    path = tmp_path / "k.db"
    for i in range(5):
        path.write_bytes(b"garbage %d " % i * 500)
        os.utime(path, (1000 + i, 1000 + i))
        DB(str(path)).close()
        path.unlink()
        for side in tmp_path.glob("k.db-*"):
            side.unlink()
    assert len(list(tmp_path.glob("k.db.corrupt-*"))) == dbmod.CORRUPT_KEEP


def test_unusable_location_falls_back_to_memory(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    db = DB(str(blocker / "sub" / "k.db"))
    assert not db.persistent
    db.set_active_pattern("p1", "h1", STEPS)      # everything still works
    db.set_counter("t", 1)
    assert db.get_active_pattern()["pattern_id"] == "p1"


def test_a_locked_database_is_not_mistaken_for_a_corrupt_one(tmp_path, monkeypatch):
    path = tmp_path / "k.db"
    first = DB(str(path))
    first.set_active_pattern("p1", "h1", STEPS)
    other = sqlite3.connect(str(path), isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    monkeypatch.setattr(DB, "BUSY_TIMEOUT_MS", 50)
    second = DB(str(path))
    assert not second.persistent
    assert not list(tmp_path.glob("k.db.corrupt-*")), "healthy data must stay put"
    other.execute("ROLLBACK")
    other.close()
    assert first.get_active_pattern()["pattern_id"] == "p1"


def test_memory_database(tmp_path):
    db = DB(":memory:")
    assert not db.persistent
    db.set_counter("t", 1)
    assert db.get_counters() == {"t": 1}
    db.close()
    db.close()  # closing twice is fine


# ---- migrations ----

def test_alpha1_patterns_are_migrated(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE patterns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern_id TEXT NOT NULL, pattern_hash TEXT NOT NULL,
            primitive TEXT NOT NULL, params TEXT NOT NULL,
            created_ts REAL NOT NULL, ttl REAL, active INTEGER NOT NULL DEFAULT 0);
        INSERT INTO patterns (pattern_id, pattern_hash, primitive, params, created_ts, ttl, active)
        VALUES ('old0', 'h0', 'pulse', '{"speed": 20}', 900.0, NULL, 0),
               ('old1', 'h1', 'rainbow', '{"speed": 1.0}', 1000.0, 3600.0, 1);
        CREATE TABLE sign_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO sign_state VALUES ('sign_schedule', '{"enabled": true, "start": "18:00", "stop": "23:00"}'),
                                      ('sign_override', '1');
        """)
    conn.commit()
    conn.close()

    db = DB(str(path))
    active = db.get_active_pattern()
    assert active["pattern_id"] == "old1"
    assert active["steps"][0]["cubes"]["2"]["primitive"] == "rainbow"
    # the row with a speed that is no longer allowed is dropped, not migrated
    assert db.conn.execute("SELECT COUNT(*) FROM patterns").fetchone()[0] == 1
    assert "18:00" in db.kv_get("sign_schedule")
    tables = {r[0] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "sign_state" not in tables
    db.set_active_pattern("new", "h", STEPS)      # the rebuilt table takes inserts


def test_alpha4_database_with_ttl_column_keeps_working(tmp_path):
    path = tmp_path / "alpha4.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE patterns (
            id INTEGER PRIMARY KEY AUTOINCREMENT, pattern_id TEXT NOT NULL,
            pattern_hash TEXT NOT NULL, steps TEXT NOT NULL,
            created_ts REAL NOT NULL, ttl REAL, active INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE counters (topic TEXT PRIMARY KEY, counter INTEGER NOT NULL);
        INSERT INTO counters VALUES ('lichtfabriek/pattern/set', 400);
        """)
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_hash, steps, created_ts, active) "
        "VALUES ('p', 'h', '[]', 1.0, 1)")
    conn.commit()
    conn.close()
    db = DB(str(path))
    assert db.get_counters() == {"lichtfabriek/pattern/set": 400}
    assert db.get_active_pattern()["steps"] == []
    db.set_active_pattern("p2", "h2", STEPS)
    assert db.get_active_pattern()["pattern_id"] == "p2"


def test_unreadable_stored_steps_are_reported_as_no_pattern(tmp_path):
    db = DB(str(tmp_path / "k.db"))
    db.conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_hash, steps, created_ts, active) "
        "VALUES ('p', 'h', '{not json', 1.0, 1)")
    assert db.get_active_pattern() is None

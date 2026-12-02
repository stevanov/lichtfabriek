"""kubusd SQLite persistence.

Holds what must survive a reboot (V3): the last-good pattern, the replay
counters, the sign schedule and override, plus a small audit ring buffer.
WAL + synchronous=FULL (V16).

Used from the MQTT thread and the main thread, never from the render loop.
One connection, one lock; a message is committed in one transaction.

The lights matter more than the bookkeeping: a corrupt database is moved
aside and recreated, and a database that cannot be opened at all (read-only
card, full disk) is replaced by an in-memory one, so kubusd always starts.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("kubusd.db")

AUDIT_RING_SIZE = 2000  # V16 cap
PATTERN_HISTORY = 20    # inactive pattern rows kept for diagnosis
CORRUPT_KEEP = 2        # quarantined copies kept

_SQLITE_CORRUPT = 11
_SQLITE_NOTADB = 26

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS patterns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pattern_id TEXT NOT NULL,
        pattern_hash TEXT NOT NULL,
        steps TEXT NOT NULL,
        created_ts REAL NOT NULL,
        active INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS counters (
        topic TEXT PRIMARY KEY,
        counter INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        topic TEXT NOT NULL,
        kind TEXT NOT NULL,
        detail TEXT NOT NULL
    )""",
)


def _is_corruption(error: sqlite3.Error) -> bool:
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in (_SQLITE_CORRUPT, _SQLITE_NOTADB)
    text = str(error).lower()
    return "malformed" in text or "not a database" in text or "corrupt" in text


class DB:
    BUSY_TIMEOUT_MS = 5000

    def __init__(self, path: str):
        self.path = path
        self.conn: sqlite3.Connection | None = None
        self.persistent = False  # False: running on the in-memory fallback
        self._lock = threading.RLock()
        self._depth = 0
        self._open()

    # ---- opening, corruption, migration ----

    def _open(self) -> None:
        if self.path == ":memory:":
            self._connect(":memory:")
            self._migrate()
            return
        for attempt in (1, 2):
            try:
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
                self._connect(self.path)
                row = self.conn.execute("PRAGMA quick_check").fetchone()
                if not row or row[0] != "ok":
                    raise sqlite3.DatabaseError("database disk image is malformed")
                self._migrate()
                self.persistent = True
                return
            except (sqlite3.Error, OSError) as e:
                self._close_quietly()
                if (attempt == 1 and isinstance(e, sqlite3.Error)
                        and _is_corruption(e) and self._quarantine()):
                    log.error("database %s is corrupt (%s): moved aside, "
                              "starting fresh", self.path, e)
                    continue
                log.error("database %s is unusable (%s): running without "
                          "persistence until this is fixed", self.path, e)
                break
        self._connect(":memory:")
        self._migrate()

    def _connect(self, target: str) -> None:
        self.conn = sqlite3.connect(target, check_same_thread=False,
                                    isolation_level=None)
        self.conn.execute(f"PRAGMA busy_timeout={int(self.BUSY_TIMEOUT_MS)}")
        if target != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")

    def _close_quietly(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
            self.conn = None

    def _quarantine(self) -> bool:
        """Move the database and its WAL files aside. True when the way is
        clear for a fresh database."""
        base = Path(self.path)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = base.with_name(f"{base.name}.corrupt-{stamp}")
        n = 0
        while target.exists():
            n += 1
            target = base.with_name(f"{base.name}.corrupt-{stamp}-{n}")
        try:
            base.rename(target)
            for suffix in ("-wal", "-shm"):
                side = base.with_name(base.name + suffix)
                if side.exists():
                    side.rename(target.with_name(target.name + suffix))
            old = sorted(
                (p for p in base.parent.glob(f"{base.name}.corrupt-*")
                 if not p.name.endswith(("-wal", "-shm"))),
                key=lambda p: p.stat().st_mtime)
            for stale in old[:-CORRUPT_KEEP]:
                for p in (stale, stale.with_name(stale.name + "-wal"),
                          stale.with_name(stale.name + "-shm")):
                    p.unlink(missing_ok=True)
        except OSError as e:
            log.error("cannot move the corrupt database aside: %s", e)
            return False
        return True

    def _migrate(self) -> None:
        """Create or upgrade the schema in one transaction."""
        with self.transaction():
            columns = {r[1] for r in self.conn.execute("PRAGMA table_info(patterns)")}
            legacy_rows = []
            if columns and "steps" not in columns:
                # alpha1 stored primitive/params; rebuild the table
                legacy_rows = self.conn.execute(
                    "SELECT pattern_id, pattern_hash, primitive, params, "
                    "created_ts, active FROM patterns ORDER BY id").fetchall()
                self.conn.execute("DROP TABLE patterns")
            for statement in _SCHEMA:
                self.conn.execute(statement)
            for pattern_id, phash, primitive, params, created, active in legacy_rows:
                steps = _legacy_steps(pattern_id, phash, primitive, params)
                if steps is None:
                    continue  # no longer valid: dropped, the default show applies
                self.conn.execute(
                    "INSERT INTO patterns (pattern_id, pattern_hash, steps, "
                    "created_ts, active) VALUES (?,?,?,?,?)",
                    (pattern_id, phash, json.dumps(steps), created, active))
            tables = {r[0] for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "sign_state" in tables:
                # pre-beta key/value table; only the schedule is worth keeping
                row = self.conn.execute(
                    "SELECT value FROM sign_state WHERE key='sign_schedule'").fetchone()
                if row:
                    self.conn.execute(
                        "INSERT OR IGNORE INTO kv (key, value) VALUES "
                        "('sign_schedule', ?)", (row[0],))
                self.conn.execute("DROP TABLE sign_state")

    @contextmanager
    def transaction(self):
        """Group writes into one commit. Re-entrant: only the outermost
        block begins and commits."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
            except BaseException:
                self._depth = 0
                self.conn.execute("ROLLBACK")
                raise
            else:
                self._depth = 0
                self.conn.execute("COMMIT")

    # ---- patterns (V3) ----

    def get_active_pattern(self) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT pattern_id, pattern_hash, steps FROM patterns "
                "WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        try:
            steps = json.loads(row[2])
        except ValueError:
            return None
        return {"pattern_id": row[0], "pattern_hash": row[1], "steps": steps}

    def set_active_pattern(self, pattern_id: str, pattern_hash: str,
                           steps: list) -> None:
        with self.transaction():
            self.conn.execute("UPDATE patterns SET active=0 WHERE active=1")
            self.conn.execute(
                "INSERT INTO patterns (pattern_id, pattern_hash, steps, "
                "created_ts, active) VALUES (?,?,?,?,1)",
                (pattern_id, pattern_hash, json.dumps(steps), time.time()))
            self.conn.execute(
                "DELETE FROM patterns WHERE active=0 AND id <= "
                "(SELECT MAX(id) FROM patterns) - ?", (PATTERN_HISTORY,))

    def clear_active_pattern(self) -> None:
        with self.transaction():
            self.conn.execute("UPDATE patterns SET active=0 WHERE active=1")

    # ---- per-topic replay counters (V13) ----

    def get_counters(self) -> dict[str, int]:
        with self._lock:
            return dict(self.conn.execute("SELECT topic, counter FROM counters"))

    def set_counter(self, topic: str, counter: int) -> None:
        with self.transaction():
            self.conn.execute(
                "INSERT INTO counters (topic, counter) VALUES (?,?) "
                "ON CONFLICT(topic) DO UPDATE SET counter=excluded.counter",
                (topic, counter))

    def reset_counters(self) -> int:
        with self.transaction():
            return self.conn.execute("DELETE FROM counters").rowcount

    # ---- key/value state (sign schedule, override, ...) ----

    def kv_get(self, key: str) -> str | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def kv_set(self, key: str, value: str | None) -> None:
        with self.transaction():
            if value is None:
                self.conn.execute("DELETE FROM kv WHERE key=?", (key,))
            else:
                self.conn.execute(
                    "INSERT INTO kv (key, value) VALUES (?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value))

    # ---- audit ring buffer (V16) ----

    def audit(self, topic: str, kind: str, detail: str) -> None:
        with self.transaction():
            self.conn.execute(
                "INSERT INTO audit (ts, topic, kind, detail) VALUES (?,?,?,?)",
                (time.time(), topic, kind, detail[:500]))
            self.conn.execute(
                "DELETE FROM audit WHERE id <= (SELECT MAX(id) FROM audit) - ?",
                (AUDIT_RING_SIZE,))

    def close(self) -> None:
        with self._lock:
            self._close_quietly()


def _legacy_steps(pattern_id, pattern_hash, primitive, params) -> list | None:
    from shared.schema import normalize_pattern

    try:
        return normalize_pattern({
            "pattern_id": pattern_id, "pattern_hash": pattern_hash,
            "primitive": primitive, "params": json.loads(params or "{}"),
        })["steps"]
    except (ValueError, TypeError):
        return None

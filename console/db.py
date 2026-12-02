"""console database: accounts, patterns with their audit data, audit log.

Everything about people lives here and only here (V6, V19): creator, posting
IP and titles never go into an MQTT payload.

One SQLite connection shared by the request threads, guarded by a lock;
every change is one transaction.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from console import passwords
from shared import crypto

AUDIT_KEEP = 5000  # audit rows kept; older ones are dropped

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        salt TEXT NOT NULL DEFAULT '',
        hash TEXT NOT NULL,
        is_admin INTEGER NOT NULL DEFAULT 0,
        must_change_password INTEGER NOT NULL DEFAULT 0,
        banned INTEGER NOT NULL DEFAULT 0,
        session_version INTEGER NOT NULL DEFAULT 0,
        created_ts REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS patterns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pattern_id TEXT UNIQUE NOT NULL,
        pattern_hash TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        creator TEXT NOT NULL,
        created_ts REAL NOT NULL,
        posting_ip TEXT NOT NULL,
        steps TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        detail TEXT NOT NULL,
        ip TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
)


class ConsoleDB:
    def __init__(self, path: str, iterations: int = passwords.ITERATIONS):
        self.path = path
        self._iterations = iterations
        self._lock = threading.RLock()
        self._depth = 0
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False,
                                    isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=5000")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self._migrate()
        # verified against for unknown usernames, so that a login attempt
        # takes the same time whether or not the account exists
        self._dummy_hash = passwords.hash_password("-", iterations)

    @contextmanager
    def transaction(self):
        """Group changes into one commit; re-entrant."""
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

    def _columns(self, table: str) -> set[str]:
        return {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        """Create or upgrade the schema, all in one transaction."""
        with self.transaction():
            columns = self._columns("patterns")
            legacy = []
            if columns and "steps" not in columns:
                # alpha1/alpha2 kept primitive/params per pattern
                legacy = [dict(r) for r in self.conn.execute("SELECT * FROM patterns")]
                self.conn.execute("DROP TABLE patterns")
            for statement in _SCHEMA:
                self.conn.execute(statement)
            for row in legacy:
                cube = {"primitive": row.get("primitive"),
                        "params": _json(row.get("params"), {})}
                steps = [{"duration_s": 60.0, "cubes": {"0": cube, "1": cube, "2": cube}}]
                self.conn.execute(
                    "INSERT INTO patterns (pattern_id, pattern_hash, title, "
                    "description, creator, created_ts, posting_ip, steps, active) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (row["pattern_id"], row.get("pattern_hash") or "", row["title"],
                     row.get("description") or "", row["creator"], row["created_ts"],
                     row["posting_ip"], json.dumps(steps), row.get("active") or 0))
            if "pattern_hash" not in self._columns("patterns"):
                self.conn.execute(
                    "ALTER TABLE patterns ADD COLUMN pattern_hash TEXT NOT NULL DEFAULT ''")
            if "session_version" not in self._columns("users"):
                self.conn.execute(
                    "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")

    # ---- users (V11: created by an admin only) ----

    def create_user(self, username: str, password: str, is_admin: bool = False,
                    must_change_password: bool = True) -> None:
        with self.transaction():
            self.conn.execute(
                "INSERT INTO users (username, salt, hash, is_admin, "
                "must_change_password, created_ts) VALUES (?,'',?,?,?,?)",
                (username, passwords.hash_password(password, self._iterations),
                 int(is_admin), int(must_change_password), time.time()))

    def get_user(self, username: str):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM users WHERE username=?", (username,)).fetchone()

    def verify_password(self, username: str, password: str) -> bool:
        user = self.get_user(username)
        if user is None:
            passwords.verify_password(password, self._dummy_hash)
            return False
        if not passwords.verify_password(password, user["hash"], user["salt"]):
            return False
        if passwords.needs_rehash(user["hash"], self._iterations):
            with self.transaction():  # upgrade the stored hash, keep the session
                self.conn.execute(
                    "UPDATE users SET salt='', hash=? WHERE username=?",
                    (passwords.hash_password(password, self._iterations), username))
        return True

    def set_password(self, username: str, password: str,
                     must_change: bool = False) -> None:
        """Set a new password. Every existing session of the user ends."""
        with self.transaction():
            self.conn.execute(
                "UPDATE users SET salt='', hash=?, must_change_password=?, "
                "session_version=session_version+1 WHERE username=?",
                (passwords.hash_password(password, self._iterations),
                 int(must_change), username))

    def set_banned(self, username: str, banned: bool) -> None:
        with self.transaction():
            self.conn.execute(
                "UPDATE users SET banned=?, session_version=session_version+1 "
                "WHERE username=?", (int(banned), username))

    def list_users(self):
        with self._lock:
            return self.conn.execute(
                "SELECT username, is_admin, banned, must_change_password, created_ts "
                "FROM users ORDER BY created_ts, id").fetchall()

    # ---- patterns (V6) ----

    def add_pattern(self, pattern_id: str, pattern_hash: str, title: str,
                    description: str, creator: str, posting_ip: str,
                    steps: list) -> None:
        with self.transaction():
            self.conn.execute(
                "INSERT INTO patterns (pattern_id, pattern_hash, title, description, "
                "creator, created_ts, posting_ip, steps) VALUES (?,?,?,?,?,?,?,?)",
                (pattern_id, pattern_hash, title, description, creator, time.time(),
                 posting_ip, json.dumps(steps)))

    @staticmethod
    def _pattern(row) -> dict:
        pattern = dict(row)
        steps = _json(pattern.get("steps"), [])
        pattern["steps"] = steps if isinstance(steps, list) else []
        return pattern

    def list_patterns(self, creator: str | None = None) -> list[dict]:
        with self._lock:
            if creator is None:
                rows = self.conn.execute(
                    "SELECT * FROM patterns ORDER BY created_ts DESC, id DESC").fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM patterns WHERE creator=? "
                    "ORDER BY created_ts DESC, id DESC", (creator,)).fetchall()
        return [self._pattern(r) for r in rows]

    def get_pattern(self, pattern_id: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM patterns WHERE pattern_id=?", (pattern_id,)).fetchone()
        return self._pattern(row) if row else None

    def get_active(self) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM patterns WHERE active=1").fetchone()
        return self._pattern(row) if row else None

    def set_active(self, pattern_id: str) -> None:
        with self.transaction():
            self.conn.execute("UPDATE patterns SET active=0 WHERE active=1")
            self.conn.execute(
                "UPDATE patterns SET active=1 WHERE pattern_id=?", (pattern_id,))

    def clear_active(self) -> None:
        with self.transaction():
            self.conn.execute("UPDATE patterns SET active=0 WHERE active=1")

    def delete_pattern(self, pattern_id: str) -> bool:
        with self.transaction():
            return self.conn.execute(
                "DELETE FROM patterns WHERE pattern_id=?", (pattern_id,)).rowcount > 0

    # ---- audit (V7) ----

    def audit(self, actor: str, action: str, detail: str = "", ip: str = "") -> None:
        with self.transaction():
            self.conn.execute(
                "INSERT INTO audit (ts, actor, action, detail, ip) VALUES (?,?,?,?,?)",
                (time.time(), actor[:64], action, detail[:500], ip[:64]))
            self.conn.execute(
                "DELETE FROM audit WHERE id <= (SELECT MAX(id) FROM audit) - ?",
                (AUDIT_KEEP,))

    def list_audit(self, limit: int = 200):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    # ---- publish counter (V13) ----

    def next_counter(self) -> int:
        """Take the next message counter: the clock in microseconds, and
        always above the last one, across restarts."""
        with self.transaction():
            row = self.conn.execute(
                "SELECT value FROM kv WHERE key='publish_counter'").fetchone()
            counter = crypto.next_counter(int(row[0]) if row else None)
            self.conn.execute(
                "INSERT INTO kv (key, value) VALUES ('publish_counter', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(counter),))
            return counter

    def close(self) -> None:
        with self._lock:
            self.conn.close()


def _json(text, default):
    try:
        return json.loads(text) if text else default
    except (ValueError, TypeError):
        return default

"""Tests for the console database and password hashing (V6, V7, V11, V13)."""

import sqlite3
import threading
import time

import pytest

from console import db as dbmod
from console import passwords
from console.db import ConsoleDB
from shared import crypto, schema

STEPS = schema.canonical_steps(
    [{"duration_s": 3, "cubes": {"0": {"primitive": "rainbow", "params": {}}}}])


@pytest.fixture()
def db(tmp_path):
    database = ConsoleDB(str(tmp_path / "console.db"), iterations=1000)
    yield database
    database.close()


# ---- passwords ----

def test_hash_carries_its_parameters():
    stored = passwords.hash_password("correct horse", iterations=1234)
    algorithm, iterations, salt, digest = stored.split("$")
    assert (algorithm, iterations) == ("pbkdf2_sha256", "1234")
    assert len(bytes.fromhex(salt)) == 16 and len(bytes.fromhex(digest)) == 32
    assert passwords.verify_password("correct horse", stored)
    assert not passwords.verify_password("wrong horse", stored)
    assert stored != passwords.hash_password("correct horse", iterations=1234), "salted"


def test_default_work_factor():
    assert passwords.ITERATIONS >= 600_000
    assert passwords.hash_password("x").split("$")[1] == str(passwords.ITERATIONS)


def test_needs_rehash():
    assert not passwords.needs_rehash(passwords.hash_password("x", 1000), 1000)
    assert passwords.needs_rehash(passwords.hash_password("x", 1000), 2000)
    assert passwords.needs_rehash("abcdef")              # alpha format
    assert passwords.needs_rehash("pbkdf2_sha256$x$y$z", 1000)


@pytest.mark.parametrize("stored", ["", "garbage", "pbkdf2_sha256$1000", "a$b$c$d",
                                    "pbkdf2_sha256$abc$zz$zz", "pbkdf2_sha256$10$zz$00"])
def test_garbage_hashes_verify_false_without_raising(stored):
    assert passwords.verify_password("x", stored) is False
    assert passwords.verify_password("x", stored, legacy_salt="nothex") is False


# ---- users ----

def test_user_lifecycle(db):
    db.create_user("bob", "bob-pass-123")
    user = db.get_user("bob")
    assert user["must_change_password"] == 1, "a new account starts with a forced change"
    assert user["is_admin"] == 0 and user["banned"] == 0 and user["session_version"] == 0
    assert user["hash"].startswith("pbkdf2_sha256$1000$") and user["salt"] == ""
    assert db.verify_password("bob", "bob-pass-123")
    assert not db.verify_password("bob", "nope")
    assert db.get_user("nobody") is None
    with pytest.raises(sqlite3.IntegrityError):
        db.create_user("bob", "again-pass-123")
    assert [u["username"] for u in db.list_users()] == ["bob"]


def test_password_change_and_ban_end_sessions(db):
    db.create_user("bob", "bob-pass-123")
    db.set_password("bob", "new-pass-1234")
    user = db.get_user("bob")
    assert user["session_version"] == 1 and user["must_change_password"] == 0
    assert db.verify_password("bob", "new-pass-1234")
    assert not db.verify_password("bob", "bob-pass-123")
    db.set_password("bob", "temp-pass-1234", must_change=True)
    assert db.get_user("bob")["must_change_password"] == 1
    db.set_banned("bob", True)
    user = db.get_user("bob")
    assert user["banned"] == 1 and user["session_version"] == 3


def test_unknown_user_costs_a_hash_too(db, monkeypatch):
    """Otherwise the response time tells which usernames exist."""
    calls = []
    real = passwords.verify_password
    monkeypatch.setattr(passwords, "verify_password",
                        lambda *a, **k: calls.append(a) or real(*a, **k))
    assert db.verify_password("nobody", "x") is False
    assert len(calls) == 1 and calls[0][1].startswith("pbkdf2_sha256$1000$")


def test_alpha_hash_is_upgraded_at_the_next_login(db):
    import hashlib

    salt = "00112233445566778899aabbccddeeff"
    legacy = hashlib.pbkdf2_hmac("sha256", b"old-pass-123", bytes.fromhex(salt), 100_000).hex()
    db.conn.execute(
        "INSERT INTO users (username, salt, hash, is_admin, created_ts) VALUES (?,?,?,1,1.0)",
        ("veteran", salt, legacy))
    assert not db.verify_password("veteran", "wrong")
    assert db.get_user("veteran")["hash"] == legacy, "a failed login changes nothing"
    assert db.verify_password("veteran", "old-pass-123")
    user = db.get_user("veteran")
    assert user["hash"].startswith("pbkdf2_sha256$1000$") and user["salt"] == ""
    assert user["session_version"] == 0, "the upgrade does not log anyone out"
    assert db.verify_password("veteran", "old-pass-123")


def test_work_factor_change_is_applied_at_login(tmp_path):
    path = str(tmp_path / "c.db")
    old = ConsoleDB(path, iterations=1000)
    old.create_user("bob", "bob-pass-123")
    old.close()
    new = ConsoleDB(path, iterations=2000)
    assert new.verify_password("bob", "bob-pass-123")
    assert new.get_user("bob")["hash"].startswith("pbkdf2_sha256$2000$")
    new.close()


# ---- patterns ----

def test_pattern_crud(db):
    db.add_pattern("p1", "h1", "First", "desc", "bob", "1.2.3.4", STEPS)
    db.add_pattern("p2", "h2", "Second", "", "carl", "5.6.7.8", STEPS)
    assert db.get_pattern("p1")["steps"] == STEPS
    assert [p["pattern_id"] for p in db.list_patterns()] == ["p2", "p1"]
    assert [p["pattern_id"] for p in db.list_patterns("bob")] == ["p1"]
    assert db.get_active() is None
    db.set_active("p1")
    db.set_active("p2")
    assert db.get_active()["pattern_id"] == "p2"
    assert [p["active"] for p in db.list_patterns()] == [1, 0], "one active pattern"
    db.clear_active()
    assert db.get_active() is None
    assert db.delete_pattern("p1") is True and db.delete_pattern("p1") is False
    assert db.get_pattern("p1") is None
    with pytest.raises(sqlite3.IntegrityError):
        db.add_pattern("p2", "h", "Dup", "", "bob", "1.2.3.4", STEPS)


def test_unreadable_steps_become_an_empty_list(db):
    db.add_pattern("p1", "h1", "T", "", "bob", "1.2.3.4", STEPS)
    db.conn.execute("UPDATE patterns SET steps='{broken' WHERE pattern_id='p1'")
    assert db.get_pattern("p1")["steps"] == []
    db.conn.execute("UPDATE patterns SET steps='{\"a\": 1}' WHERE pattern_id='p1'")
    assert db.get_pattern("p1")["steps"] == []


# ---- audit ----

def test_audit_log_is_bounded(db, monkeypatch):
    """It used to grow without limit, also from anonymous requests."""
    monkeypatch.setattr(dbmod, "AUDIT_KEEP", 40)
    for i in range(100):
        db.audit("bob", "login", str(i), "1.2.3.4")
    rows = db.list_audit(limit=1000)
    assert len(rows) == 40 and rows[0]["detail"] == "99" and rows[-1]["detail"] == "60"
    db.audit("x" * 500, "a", "d" * 5000, "i" * 500)
    row = db.list_audit(1)[0]
    assert (len(row["actor"]), len(row["detail"]), len(row["ip"])) == (64, 500, 64)


# ---- publish counter ----

def test_counter_follows_the_clock_and_survives_restarts(tmp_path, monkeypatch):
    path = str(tmp_path / "c.db")
    db = ConsoleDB(path, iterations=1000)
    first = db.next_counter()
    assert abs(first / crypto.TICKS_PER_SECOND - time.time()) < 5
    burst = [db.next_counter() for _ in range(50)]
    assert burst == sorted(set(burst)) and burst[0] > first
    db.close()
    monkeypatch.setattr(time, "time", lambda: 1000.0)     # the clock jumped back
    db = ConsoleDB(path, iterations=1000)
    assert db.next_counter() == burst[-1] + 1
    db.close()


def test_a_console_that_lost_its_database_still_counts_higher(tmp_path):
    """The blocker: a fresh console restarted at 1 and the Pi, having seen
    400, refused everything while the console reported 'published'. Also
    right after a burst, however fast the disk is."""
    old = ConsoleDB(str(tmp_path / "old.db"), iterations=1000)
    seen_by_pi = [old.next_counter() for _ in range(400)][-1]
    old.close()
    assert seen_by_pi <= time.time() * crypto.TICKS_PER_SECOND, "not ahead of the clock"
    fresh = ConsoleDB(str(tmp_path / "fresh.db"), iterations=1000)
    assert fresh.next_counter() > seen_by_pi
    fresh.close()


def test_concurrent_counters_are_unique(db):
    taken, errors = [], []

    def work():
        try:
            for _ in range(100):
                taken.append(db.next_counter())
                db.audit("t", "a", "d")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(set(taken)) == 400


# ---- migrations ----

def test_alpha2_database_is_migrated(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
            salt TEXT NOT NULL, hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0,
            must_change_password INTEGER NOT NULL DEFAULT 0,
            banned INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL);
        INSERT INTO users (username, salt, hash, is_admin, created_ts)
        VALUES ('admin', '00', 'ff', 1, 1.0);
        CREATE TABLE patterns (
            id INTEGER PRIMARY KEY AUTOINCREMENT, pattern_id TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            creator TEXT NOT NULL, created_ts REAL NOT NULL, posting_ip TEXT NOT NULL,
            primitive TEXT NOT NULL, params TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 0);
        INSERT INTO patterns (pattern_id, title, creator, created_ts, posting_ip,
                              primitive, params, active)
        VALUES ('old1', 'Legacy', 'admin', 1000.0, '1.2.3.4', 'pulse', '{"speed": 2}', 1);
        CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO kv VALUES ('publish_counter', '400');
        """)
    conn.commit()
    conn.close()

    db = ConsoleDB(str(path), iterations=1000)
    old = db.get_pattern("old1")
    assert old["active"] == 1 and old["pattern_hash"] == ""
    assert old["steps"][0]["cubes"]["1"] == {"primitive": "pulse", "params": {"speed": 2}}
    schema.canonical_steps(old["steps"])
    db.add_pattern("new1", "h", "Fresh", "", "admin", "127.0.0.1", STEPS)
    assert db.get_user("admin")["session_version"] == 0
    db.create_user("bob", "bob-pass-123")
    assert db.next_counter() > 400
    db.close()
    ConsoleDB(str(path), iterations=1000).close()         # and opening again is a no-op

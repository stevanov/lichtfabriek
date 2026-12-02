"""Tests for the kubusd controller: authenticate, validate, apply, persist
(V2, V3, V13, V14, V15, V16, V18, V19)."""

import json
import logging

import pytest

from kubusd import controller as controller_module
from kubusd.config import Config
from kubusd.controller import Controller
from kubusd.db import DB
from kubusd.engine import Engine
from kubusd.scheduler import OVERRIDE_TTL, SignControl
from shared import animation, crypto, schema

KEY = crypto.new_key()
NOW = 1_800_000_000.0          # the wall clock in these tests
RED = {"primitive": "static", "params": {"colors": [[255, 0, 0]], "brightness": 1.0}}
GREEN = {"primitive": "static", "params": {"colors": [[0, 255, 0]], "brightness": 1.0}}
EVENING = {"enabled": True, "start": "18:00", "stop": "23:00"}


class World:
    def __init__(self):
        self.mono = 500.0
        self.wall = NOW
        self.synced = True

    def advance(self, seconds):
        self.mono += seconds
        self.wall += seconds


class Rig:
    """A controller with everything around it, restartable on the same DB."""

    def __init__(self, tmp_path, world=None, **env):
        env.setdefault("PAYLOAD_KEY", KEY)
        env.setdefault("SQLITE_PATH", str(tmp_path / "kubusd.db"))
        self.cfg = Config.from_env(None, environ=env)
        self.cfg.validate()
        self.world = world or World()
        self.topics = self.cfg.topics
        self.changes = 0
        self.start()

    def start(self):
        w = self.world
        self.db = DB(self.cfg.sqlite_path)
        self.engine = Engine(clock=lambda: w.mono)
        self.sign = SignControl(self.cfg.tzinfo, monotonic=lambda: w.mono,
                                wall=lambda: w.wall, clock_ok=lambda now: w.synced)
        self.ctl = Controller(self.cfg, self.db, self.engine, self.sign, version="vtest",
                              monotonic=lambda: w.mono, wall=lambda: w.wall,
                              clock_ok=lambda now: w.synced)
        self.ctl.on_change = self._changed
        self.ctl.restore()

    def _changed(self):
        self.changes += 1

    def restart(self):
        self.db.close()
        self.start()

    def seal(self, topic, message, counter, key=KEY, key_id="k1"):
        return crypto.seal(topic, message, key, key_id, counter)

    def send(self, topic, message, counter, retained=False, **kw):
        self.ctl.handle(topic, self.seal(topic, message, counter, **kw), retained)

    def pattern(self, spec, counter, pattern_id="p1", **kw):
        steps = [{"duration_s": 5, "cubes": {"0": spec}}]
        message = {"pattern_id": pattern_id,
                   "pattern_hash": schema.pattern_hash(schema.canonical_steps(steps)),
                   "steps": steps}
        self.send(self.topics.pattern_set, message, counter, **kw)

    def cube0(self):
        return self.engine.render()[0]

    def audit(self):
        return [tuple(r) for r in self.db.conn.execute(
            "SELECT kind, detail FROM audit ORDER BY id")]

    def showing_default(self):
        return self.cube0() == animation.evaluate(
            "rainbow", 0.0, {"speed": 1.0, "brightness": 0.6})


@pytest.fixture()
def rig(tmp_path):
    rig = Rig(tmp_path)
    yield rig
    rig.db.close()


# ---- patterns ----

def test_first_boot_runs_the_default_show(rig):
    assert rig.showing_default()
    assert rig.ctl.status()["pattern"] is None


def test_pattern_is_applied_persisted_and_resumed(rig):
    rig.pattern(RED, counter=10)
    assert rig.cube0() == [1.0, 0.0, 0.0]
    status = rig.ctl.status()
    assert status["pattern"]["id"] == "p1" and len(status["pattern"]["hash"]) == 16
    assert rig.audit() == [("apply", f"pattern p1 {status['pattern']['hash']} (1 steps)")]
    assert rig.changes == 1
    rig.restart()                                   # power cycle (V3)
    assert rig.cube0() == [1.0, 0.0, 0.0]
    assert rig.ctl.status()["pattern"]["id"] == "p1"


def test_legacy_single_primitive_message_is_accepted(rig):
    rig.send(rig.topics.pattern_set, {"pattern_id": "old", "pattern_hash": "h",
                                      "primitive": "static",
                                      "params": {"colors": [[0, 0, 255]], "brightness": 1}},
             counter=1)
    assert rig.engine.render() == [[0.0, 0.0, 1.0]] * 3   # V22: all cubes


def test_replay_is_rejected_and_the_show_goes_on(rig):
    rig.pattern(RED, counter=10)
    rig.pattern(GREEN, counter=9, pattern_id="older")
    assert rig.cube0() == [1.0, 0.0, 0.0]
    reject = rig.ctl.status()["reject"]
    assert reject["topic"] == "pattern/set" and "replay" in reject["reason"]
    assert rig.audit()[-1][0] == "replay"
    assert rig.ctl.forged == 0, "an old authentic message is not a forgery"


def test_the_retained_message_coming_round_again_is_not_news(rig, caplog):
    """After every reconnect the broker resends the retained message. That
    is the one the Pi already runs: no warning, no audit row, no status."""
    rig.pattern(RED, counter=10)
    before = (rig.audit(), rig.changes)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            rig.pattern(RED, counter=10, retained=True)
    assert (rig.audit(), rig.changes) == before
    assert not caplog.records and rig.ctl.status()["reject"] is None


def test_counters_are_per_topic_and_survive_a_restart(rig):
    rig.pattern(RED, counter=100)
    rig.send(rig.topics.sign_schedule, {"schedule": EVENING}, counter=5)
    assert rig.sign.schedule == EVENING, "a lower counter on another topic is fine"
    rig.restart()
    rig.pattern(GREEN, counter=100)
    rig.send(rig.topics.sign_schedule, {"schedule": dict(EVENING, stop="22:00")}, counter=5)
    assert rig.cube0() == [1.0, 0.0, 0.0] and rig.sign.schedule == EVENING
    rig.pattern(GREEN, counter=101)
    assert rig.cube0() == [0.0, 1.0, 0.0]


def test_forged_and_malformed_messages_are_dropped(rig):
    rig.pattern(RED, counter=10)
    topic = rig.topics.pattern_set
    rig.ctl.handle(topic, b"")
    rig.ctl.handle(topic, b"garbage" * 20)
    rig.ctl.handle(topic, b"x" * (schema.MAX_MESSAGE_BYTES + 1))
    rig.pattern(GREEN, counter=11, key=crypto.new_key())          # wrong key
    rig.pattern(GREEN, counter=11, key_id="k2")                   # unknown key id
    wrong_topic = rig.seal(rig.topics.sign_set, {"on": True}, 11)
    rig.ctl.handle(topic, wrong_topic)                            # moved to another topic
    assert rig.cube0() == [1.0, 0.0, 0.0]
    assert rig.ctl.forged == 6
    assert rig.ctl.status()["reject"] is None, "forgeries are not reported as rejects"
    kinds = [k for k, _ in rig.audit()]
    assert kinds == ["apply", "reject", "reject", "drop", "reject", "reject", "reject"]
    assert rig.db.get_counters() == {topic: 10}


def test_a_console_on_another_release_is_named_in_the_log(rig, caplog):
    """The Pi cannot tell that console: its status is as unreadable there as
    the console's messages are here. So the journal has to say it."""
    rig.pattern(RED, counter=10)
    topic = rig.topics.pattern_set
    theirs = rig.seal(topic, {"default": True}, 11)
    with caplog.at_level(logging.WARNING):
        rig.ctl.handle(topic, bytes([3]) + theirs[1:])
    reason = "envelope version 3, this is version 2: the sender runs another release"
    assert [r.getMessage() for r in caplog.records] == [f"{topic}: {reason}"]
    assert rig.audit()[-1] == ("reject", reason)
    assert rig.cube0() == [1.0, 0.0, 0.0], "the show goes on"
    assert rig.ctl.forged == 1 and rig.ctl.status()["reject"] is None
    assert rig.db.get_counters() == {topic: 10}


def test_a_flood_is_audited_and_logged_at_a_limited_rate(rig, caplog):
    with caplog.at_level(logging.WARNING):
        for _ in range(500):
            rig.ctl.handle(rig.topics.pattern_set, b"flood" * 10)
    assert rig.ctl.forged == 500
    assert len(rig.audit()) == controller_module.AUDIT_LIMIT_PER_MINUTE
    assert len(caplog.records) == controller_module.AUDIT_LIMIT_PER_MINUTE
    rig.world.advance(61)
    rig.ctl.handle(rig.topics.pattern_set, b"flood" * 10)
    assert len(rig.audit()) == controller_module.AUDIT_LIMIT_PER_MINUTE + 1


@pytest.mark.parametrize("message", [
    {"pattern_id": "p", "pattern_hash": "h",
     "steps": [{"duration_s": 10**400, "cubes": {"0": None}}]},
    {"pattern_id": "p", "pattern_hash": "h", "primitive": "rainbow",
     "params": {"ttl": "soon"}},
    {"pattern_id": "p", "pattern_hash": "h", "primitive": "sine",
     "params": {"colors": [[255, 0, 0]]}},
    {"pattern_id": "p", "pattern_hash": "h", "primitive": "strobe",
     "params": {"speed": 20}},
    {"pattern_id": "bad id", "pattern_hash": "h", "steps": []},
    {"steps": {"deep": [[[[[[[[[[1]]]]]]]]]]}},
    {},
])
def test_authentic_but_invalid_messages_change_nothing(rig, message):
    rig.pattern(RED, counter=10)
    rig.send(rig.topics.pattern_set, message, counter=20)
    assert rig.cube0() == [1.0, 0.0, 0.0]
    assert rig.ctl.status()["reject"]["topic"] == "pattern/set"
    assert rig.audit()[-1][0] == "invalid"
    # the counter is not used up: once a release understands the message
    # (or the console sends a corrected one) it is still acceptable
    assert rig.db.get_counters() == {rig.topics.pattern_set: 10}
    rig.pattern(GREEN, counter=15)
    assert rig.cube0() == [0.0, 1.0, 0.0]


def test_nothing_can_make_handle_raise(rig, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(rig.engine, "set_steps", boom)
    rig.pattern(RED, counter=10)           # an exception inside paho's thread
    monkeypatch.undo()                     # would end all MQTT handling
    rig.pattern(GREEN, counter=11)
    assert rig.cube0() == [0.0, 1.0, 0.0]


def test_revoke_returns_to_the_default_show_for_good(rig):
    """Revoke used to publish 'off': dark cubes until the next reboot, which
    then brought the rainbow back. Now it is the default show at once, and
    still the default show after a reboot."""
    rig.pattern(RED, counter=10)
    rig.send(rig.topics.pattern_set, {"default": True}, counter=11)
    assert rig.showing_default() and rig.ctl.status()["pattern"] is None
    assert rig.audit()[-1] == ("apply", "default show")
    rig.restart()
    assert rig.showing_default()
    rig.pattern(RED, counter=10, retained=True)     # the revoked pattern, replayed
    assert rig.showing_default(), "a revoked pattern cannot come back (V15)"


def test_stored_pattern_that_is_no_longer_valid_falls_back_to_default(rig):
    """A pattern stored by an older release with looser rules used to crash
    kubusd at startup, before it ever reached the broker."""
    stale = [{"duration_s": 5, "cubes": {"0": {"primitive": "sine",
                                              "params": {"colors": [[255, 0, 0]]}}}}]
    rig.db.set_active_pattern("stale", "h", stale)
    rig.db.set_counter(rig.topics.pattern_set, 50)
    rig.restart()
    assert rig.showing_default()
    assert rig.db.get_active_pattern() is None
    rig.pattern(RED, counter=51)                    # and MQTT still works
    assert rig.cube0() == [1.0, 0.0, 0.0]


def test_database_failure_does_not_stop_the_show(rig, monkeypatch):
    def broken():
        raise OSError("disk I/O error")

    monkeypatch.setattr(rig.db, "transaction", broken)
    rig.pattern(RED, counter=10)
    assert rig.cube0() == [1.0, 0.0, 0.0], "applied although it could not be stored"
    assert rig.ctl.persist_errors == 1
    rig.pattern(GREEN, counter=9)
    assert rig.cube0() == [1.0, 0.0, 0.0], "replay protection still works in memory"


def test_restore_survives_a_broken_database(tmp_path, monkeypatch):
    rig = Rig(tmp_path)

    def broken(*args, **kwargs):
        raise OSError("disk I/O error")

    for name in ("get_counters", "get_active_pattern", "kv_get"):
        monkeypatch.setattr(rig.db, name, broken)
    rig.ctl.restore()
    assert rig.showing_default() and rig.sign.enabled()


# ---- sign ----

def test_sign_schedule_is_applied_persisted_and_beats_the_env(tmp_path):
    env_schedule = '{"enabled": true, "start": "08:00", "stop": "09:00"}'
    rig = Rig(tmp_path, SIGN_SCHEDULE=env_schedule)
    assert rig.sign.schedule["start"] == "08:00"
    rig.send(rig.topics.sign_schedule, {"schedule": EVENING}, counter=1)
    assert rig.sign.schedule == EVENING
    rig.restart()
    assert rig.sign.schedule == EVENING, "the console's schedule wins over .env"
    rig.send(rig.topics.sign_schedule, {"schedule": {"start": "25:00", "stop": "x"}}, counter=2)
    assert rig.sign.schedule == EVENING and rig.audit()[-1][0] == "invalid"
    off = dict(EVENING, enabled=False)
    rig.send(rig.topics.sign_schedule, {"schedule": off}, counter=3)
    assert rig.audit()[-1] == ("apply", "sign schedule off (always on)")


def override_counter(age_seconds=0.0):
    return int((NOW - age_seconds) * crypto.TICKS_PER_SECOND)


def test_sign_override_runs_for_an_hour_and_survives_a_restart(rig):
    rig.send(rig.topics.sign_set, {"on": False}, counter=override_counter())
    assert not rig.sign.enabled()
    assert rig.sign.override() == (False, pytest.approx(OVERRIDE_TTL))
    rig.world.advance(600)
    rig.restart()
    assert rig.sign.override() == (False, pytest.approx(OVERRIDE_TTL - 600))
    rig.world.advance(OVERRIDE_TTL)
    rig.restart()
    assert rig.sign.override() is None and rig.sign.enabled()
    assert rig.db.kv_get("sign_override") is None


def test_an_override_that_waited_at_the_broker_has_partly_run_out(rig):
    """The override used to start counting when the Pi received it, so one
    that sat at the broker for hours came back to life."""
    rig.send(rig.topics.sign_set, {"on": False}, counter=override_counter(age_seconds=2400))
    assert rig.sign.override() == (False, pytest.approx(OVERRIDE_TTL - 2400))
    rig.send(rig.topics.sign_set, {"on": True}, counter=override_counter(age_seconds=2000))
    assert rig.sign.override() == (True, pytest.approx(OVERRIDE_TTL - 2000))


def test_an_override_older_than_an_hour_is_ignored_but_not_reusable(rig):
    stale = override_counter(age_seconds=OVERRIDE_TTL + 60)
    rig.send(rig.topics.sign_set, {"on": False}, counter=stale)
    assert rig.sign.override() is None and rig.sign.enabled()
    assert "expired" in rig.audit()[-1][1]
    assert rig.db.get_counters() == {rig.topics.sign_set: stale}


def test_override_without_a_trustworthy_clock(rig):
    rig.world.synced = False
    # a live command is taken at face value
    rig.send(rig.topics.sign_set, {"on": False}, counter=10)
    assert rig.sign.override() == (False, pytest.approx(OVERRIDE_TTL))
    # a retained one could be any age: not applied
    rig.send(rig.topics.sign_set, {"on": True}, counter=11, retained=True)
    assert rig.sign.override()[0] is False
    assert "age is unknown" in rig.audit()[-1][1]
    # and nothing is restored at boot while the clock cannot be trusted
    rig.restart()
    assert rig.sign.override() is None


@pytest.mark.parametrize("message", [{"on": "yes"}, {"on": 1}, {}, {"on": True, "x": 1}])
def test_invalid_sign_set(rig, message):
    rig.send(rig.topics.sign_set, message, counter=override_counter())
    assert rig.sign.override() is None and rig.audit()[-1][0] == "invalid"


# ---- status ----

def test_status_is_small_plain_and_impersonal(rig):
    rig.pattern(RED, counter=10)
    rig.send(rig.topics.sign_set, {"on": True}, counter=override_counter())
    rig.send(rig.topics.sign_schedule, {"schedule": EVENING}, counter=3)
    rig.pattern(GREEN, counter=5)                   # a reject to report
    rig.world.advance(42)
    status = json.loads(json.dumps(rig.ctl.status()))
    assert status["v"] == "vtest" and status["up"] == 42 and status["clock"] is True
    assert status["ts"] == int(NOW + 42)
    assert status["sign"] == {"on": True, "schedule": EVENING,
                              "override": {"on": True, "left": OVERRIDE_TTL - 42}}
    assert status["db"] is True and status["forged"] == 0
    assert "replay" in status["reject"]["reason"]
    # V19: nothing about people in what leaves the Pi
    text = json.dumps(status)
    for word in ("creator", "user", "ip", "title"):
        assert f'"{word}"' not in text
    sealed = crypto.seal(rig.topics.status, status, KEY, "k1", 1)
    assert len(sealed) < 1024


def test_topic_prefix_is_honoured(tmp_path):
    rig = Rig(tmp_path, MQTT_TOPIC_PREFIX="lf/alkmaar")
    assert rig.topics.pattern_set == "lf/alkmaar/pattern/set"
    rig.pattern(RED, counter=1)
    assert rig.cube0() == [1.0, 0.0, 0.0]
    default_topic = schema.topics().pattern_set
    rig.ctl.handle(default_topic, rig.seal(default_topic, {"default": True}, 2))
    assert rig.cube0() == [1.0, 0.0, 0.0], "other installations' topics are not ours"
    rig.pattern(GREEN, counter=0)
    assert rig.ctl.status()["reject"]["topic"] == "pattern/set"

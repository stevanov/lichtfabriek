"""kubusd controller: applies authenticated messages to the running show.

Every message is authenticated (AEAD + per-topic replay counter, V2/V13) and
validated (schema + safety caps, V14) before anything changes. A message that
fails is logged, audited at a limited rate and otherwise ignored: the current
pattern keeps running (V3).

Runs on the MQTT thread. The render loop only reads what this hands to the
engine and to SignControl, never the database: a pattern is applied to the
show first and persisted second, so a slow or broken SD card cannot stop or
stall the lights.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time

from kubusd.scheduler import OVERRIDE_TTL, clock_synced
from shared import crypto, schema

log = logging.getLogger("kubusd.controller")

AUDIT_LIMIT_PER_MINUTE = 30  # V16: a flood must not wear out the SD card


class _Throttle:
    """Allow the first `limit` events per minute."""

    def __init__(self, limit: int):
        self._limit = limit
        self._window = float("-inf")
        self._count = 0

    def allow(self, now: float) -> bool:
        if now - self._window >= 60.0:
            self._window = now
            self._count = 0
        self._count += 1
        return self._count <= self._limit


class Controller:
    def __init__(self, cfg, db, engine, sign, version: str = "",
                 monotonic=time.monotonic, wall=time.time,
                 clock_ok=clock_synced):
        self.cfg = cfg
        self.db = db
        self.engine = engine
        self.sign = sign
        self.version = version
        self.on_change = None  # called after anything worth a status update
        self.boot_id = secrets.token_hex(4)
        self.forged = 0          # messages that failed authentication
        self.persist_errors = 0
        self._monotonic = monotonic
        self._wall = wall
        self._clock_ok = clock_ok
        self._started = monotonic()
        topics = cfg.topics
        self._handlers = {
            topics.pattern_set: self._apply_pattern,
            topics.sign_set: self._apply_sign_set,
            topics.sign_schedule: self._apply_sign_schedule,
        }
        self._counters: dict[str, int] = {}
        self._active: dict | None = None  # showing pattern; None = default show
        self._last_reject: dict | None = None
        self._audit_throttle = _Throttle(AUDIT_LIMIT_PER_MINUTE)
        self._lock = threading.Lock()

    # ---- startup ----

    def restore(self) -> None:
        """Pick up where the last run stopped (V3). Whatever is unusable is
        skipped: the worst case is the default show with the sign on."""
        try:
            self._counters = self.db.get_counters()
        except Exception as e:  # noqa: BLE001
            log.error("cannot read the replay counters: %s", e)
        self._restore_pattern()
        self._restore_sign()

    def _restore_pattern(self) -> None:
        try:
            stored = self.db.get_active_pattern()
        except Exception as e:  # noqa: BLE001
            log.error("cannot read the stored pattern: %s", e)
            stored = None
        if stored is not None:
            try:
                steps = schema.canonical_steps(stored["steps"])
                self.engine.set_steps(steps)
                self._active = {"id": stored["pattern_id"],
                                "hash": stored["pattern_hash"]}
                log.info("resumed pattern %s %s (%d steps)", stored["pattern_id"],
                         stored["pattern_hash"], len(steps))
                return
            except ValueError as e:
                # written by an older version with looser rules
                log.warning("stored pattern %s is no longer valid (%s)",
                            stored["pattern_id"], e)
                self._persist(self.db.clear_active_pattern)
        self.engine.show_default()
        log.info("default show")

    def _restore_sign(self) -> None:
        schedule = self.cfg.sign_schedule
        try:
            raw = self.db.kv_get("sign_schedule")
            if raw:
                schedule = schema.canonical_schedule(json.loads(raw))
        except Exception as e:  # noqa: BLE001
            log.warning("stored sign schedule ignored: %s", e)
        self.sign.set_schedule(schedule)
        try:
            raw = self.db.kv_get("sign_override")
            if raw:
                stored = json.loads(raw)
                wall = self._wall()
                left = float(stored["until"]) - wall
                if self._clock_ok(wall) and 0 < left <= OVERRIDE_TTL:
                    self.sign.set_override(bool(stored["on"]), left)
                else:
                    self.db.kv_set("sign_override", None)
        except Exception as e:  # noqa: BLE001
            log.warning("stored sign override ignored: %s", e)

    # ---- inbound messages ----

    def handle(self, topic: str, payload: bytes, retained: bool = False) -> None:
        """Process one MQTT message. Never raises."""
        try:
            with self._lock:
                self._handle(topic, payload, retained)
        except Exception:  # noqa: BLE001
            log.exception("error while handling a message on %s", topic)

    def _handle(self, topic: str, payload: bytes, retained: bool) -> None:
        apply = self._handlers.get(topic)
        if apply is None:
            return
        if len(payload) > schema.MAX_MESSAGE_BYTES:
            self.forged += 1
            self._audit(topic, "drop", f"message too large ({len(payload)} bytes)")
            return
        last = self._counters.get(topic, -1)
        try:
            auth = crypto.open_envelope(topic, payload, self.cfg.keys,
                                        last_counter=last)
        except crypto.Replay as e:
            if e.counter == last:
                # the retained message we already applied, delivered again
                log.debug("%s: already applied (counter %d)", topic, last)
                return
            self._reject(topic, "replay", str(e))
            return
        except crypto.Reject as e:
            self.forged += 1
            self._audit(topic, "reject", str(e))
            return
        try:
            detail, persist = apply(auth, retained)
        except ValueError as e:
            # authentic but not acceptable. The counter is not advanced, so
            # the retained message is picked up after an upgrade that
            # understands it.
            self._reject(topic, "invalid", str(e))
            return
        self._counters[topic] = auth.counter

        def commit():
            with self.db.transaction():
                if persist is not None:
                    persist()
                self.db.set_counter(topic, auth.counter)
                self.db.audit(topic, "apply", detail)

        self._persist(commit)
        log.info("%s: %s", topic, detail)
        self._changed()

    def _apply_pattern(self, auth, retained: bool):
        pattern = schema.normalize_pattern(auth.message)
        if pattern.get("default"):
            self.engine.show_default()
            self._active = None
            return "default show", self.db.clear_active_pattern
        steps = pattern["steps"]
        self.engine.set_steps(steps)
        self._active = {"id": pattern["pattern_id"], "hash": pattern["pattern_hash"]}
        return (
            f"pattern {pattern['pattern_id']} {pattern['pattern_hash']} "
            f"({len(steps)} steps)",
            lambda: self.db.set_active_pattern(
                pattern["pattern_id"], pattern["pattern_hash"], steps),
        )

    def _apply_sign_set(self, auth, retained: bool):
        on = schema.validate_sign_set(auth.message)["on"]
        wall = self._wall()
        left = OVERRIDE_TTL
        if self._clock_ok(wall):
            # the counter is the console's clock: an override that sat at
            # the broker while the Pi was away has (partly) run out
            left = OVERRIDE_TTL - max(0.0, wall - auth.issued_at)
            if left <= 0:
                return "sign override ignored: it expired before it arrived", None
        elif retained:
            return ("sign override ignored: its age is unknown "
                    "(clock not synchronised)"), None
        self.sign.set_override(on, left)
        state = json.dumps({"on": on, "until": wall + left})
        return (f"sign override {'on' if on else 'off'} for {left / 60:.0f} min",
                lambda: self.db.kv_set("sign_override", state))

    def _apply_sign_schedule(self, auth, retained: bool):
        schedule = schema.validate_sign_schedule(auth.message)["schedule"]
        self.sign.set_schedule(schedule)
        state = json.dumps(schedule)
        if schedule["enabled"]:
            detail = f"sign schedule {schedule['start']}-{schedule['stop']}"
        else:
            detail = "sign schedule off (always on)"
        return detail, lambda: self.db.kv_set("sign_schedule", state)

    # ---- bookkeeping ----

    def _reject(self, topic: str, kind: str, reason: str) -> None:
        """An authentic message that was not applied: worth telling the
        console about."""
        self._last_reject = {
            "topic": topic[len(self.cfg.mqtt_topic_prefix) + 1:],
            "reason": reason[:200],
            "ts": int(self._wall()),
        }
        self._audit(topic, kind, reason)
        self._changed()

    def _audit(self, topic: str, kind: str, detail: str) -> None:
        """Log and audit a message that was not applied, both at a limited
        rate (V16): anyone can publish to a public broker."""
        if self._audit_throttle.allow(self._monotonic()):
            log.warning("%s: %s", topic, detail)
            self._persist(lambda: self.db.audit(topic, kind, detail))

    def _persist(self, write) -> None:
        try:
            write()
        except Exception as e:  # noqa: BLE001
            self.persist_errors += 1
            if self.persist_errors <= 5 or self.persist_errors % 100 == 0:
                log.error("cannot write to the database (%s): the show goes "
                          "on, but this change is lost at the next restart", e)

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                log.exception("status callback failed")

    # ---- status for the console ----

    def status(self) -> dict:
        """What the Pi is doing. Nothing personal in here (V19)."""
        wall = self._wall()
        override = self.sign.override()
        return {
            "v": self.version,
            "boot": self.boot_id,
            "up": int(self._monotonic() - self._started),
            "ts": int(wall),
            "clock": bool(self._clock_ok(wall)),
            "pattern": dict(self._active) if self._active else None,
            "sign": {
                "on": self.sign.enabled(),
                "override": None if override is None else
                {"on": override[0], "left": int(override[1])},
                "schedule": self.sign.schedule,
            },
            "db": bool(self.db.persistent),
            "render_errors": self.engine.render_errors,
            "forged": self.forged,
            "reject": self._last_reject,
        }

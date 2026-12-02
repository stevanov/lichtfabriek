"""kubusd sign control: when the hammer sign runs (V5, V18).

The animation itself is fixed (`shared.animation.sign_frame`). This module
decides whether the sign is lit at all:

1. a manual override (on or off) wins while it lasts, at most OVERRIDE_TTL;
2. otherwise, without a trustworthy clock, the sign is on (the Pi has no
   RTC, so before the first time sync a schedule cannot be evaluated);
3. otherwise the schedule decides; with no schedule the sign is on 24/7.

`SignControl` keeps all of this in memory: the render loop reads it every
frame and must not touch the database.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from shared import animation

OVERRIDE_TTL = 3600.0  # a manual override ends after an hour (V18)

# Before this the clock is certainly wrong: 2026-01-01 UTC, older than any
# release of this code.
CLOCK_FLOOR = 1767225600

_TIMESYNC_DIR = Path("/run/systemd/timesync")


def clock_synced(now: float | None = None) -> bool:
    """Can the wall clock be trusted?

    False for an impossible date, and false while systemd-timesyncd runs but
    has not synchronised since boot. Where timesyncd is not in use (RTC,
    another NTP client, a dev machine) a plausible date is taken as correct.
    """
    now = time.time() if now is None else now
    if now < CLOCK_FLOOR:
        return False
    try:
        if _TIMESYNC_DIR.is_dir():
            return (_TIMESYNC_DIR / "synchronized").exists()
    except OSError:
        pass
    return True


def schedule_allows(schedule: dict | None, local_now: datetime) -> bool:
    """Is the sign lit at `local_now` under `schedule` (canonical form)?"""
    if not schedule or not schedule.get("enabled", True):
        return True
    start = _minutes(schedule["start"])
    stop = _minutes(schedule["stop"])
    now = local_now.hour * 60 + local_now.minute
    if start == stop:
        return True
    if start < stop:
        return start <= now < stop
    return now >= start or now < stop  # runs past midnight


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


class SignControl:
    _CACHE_SECONDS = 1.0

    def __init__(self, tzinfo=None, schedule: dict | None = None,
                 monotonic=time.monotonic, wall=time.time,
                 clock_ok=clock_synced):
        self._tz = tzinfo
        self._monotonic = monotonic
        self._wall = wall
        self._clock_ok = clock_ok
        self._schedule = schedule
        self._override: tuple[bool, float] | None = None  # (on, deadline)
        self._cache = (True, float("-inf"))               # (enabled, until)
        self._started = monotonic()

    # ---- written by the controller (MQTT thread) ----

    @property
    def schedule(self) -> dict | None:
        return self._schedule

    def set_schedule(self, schedule: dict | None) -> None:
        self._schedule = schedule
        self._cache = (True, float("-inf"))

    def set_override(self, on: bool, seconds: float = OVERRIDE_TTL) -> None:
        """Force the sign on or off for `seconds` from now."""
        self._override = (on, self._monotonic() + min(seconds, OVERRIDE_TTL))
        self._cache = (True, float("-inf"))

    def override(self, now: float | None = None) -> tuple[bool, float] | None:
        """The running override as (on, seconds left), or None."""
        override = self._override
        if override is None:
            return None
        left = override[1] - (self._monotonic() if now is None else now)
        return (override[0], left) if left > 0 else None

    # ---- read by the render loop ----

    def enabled(self, now: float | None = None) -> bool:
        now = self._monotonic() if now is None else now
        value, until = self._cache
        if now < until:
            return value
        value = self._evaluate(now)
        self._cache = (value, now + self._CACHE_SECONDS)
        return value

    def _evaluate(self, now: float) -> bool:
        override = self.override(now)
        if override is not None:
            return override[0]
        schedule = self._schedule
        if not schedule or not schedule.get("enabled", True):
            return True
        wall = self._wall()
        if not self._clock_ok(wall):
            return True
        return schedule_allows(schedule, datetime.fromtimestamp(wall, self._tz))

    def frame(self, now: float | None = None) -> list[bool]:
        """The five sign outputs right now (all off while the sign is off)."""
        now = self._monotonic() if now is None else now
        if not self.enabled(now):
            return [False] * len(animation.SIGN_OUTPUTS)
        return animation.sign_frame(now - self._started)

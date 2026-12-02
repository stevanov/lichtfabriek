"""Tests for when the sign runs: schedule, override, clock (V5, V18)."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from kubusd import scheduler
from kubusd.scheduler import OVERRIDE_TTL, SignControl, clock_synced, schedule_allows
from shared import animation

EVENING = {"enabled": True, "start": "18:00", "stop": "23:00"}
NIGHT = {"enabled": True, "start": "22:00", "stop": "06:00"}
ALL_OFF = [False] * 5


def at(hhmm: str) -> datetime:
    return datetime(2026, 12, 2, int(hhmm[:2]), int(hhmm[3:]))


@pytest.mark.parametrize("schedule, hhmm, lit", [
    (None, "03:00", True),                       # no schedule: 24/7
    ({}, "03:00", True),
    (dict(EVENING, enabled=False), "03:00", True),
    (EVENING, "17:59", False),
    (EVENING, "18:00", True),
    (EVENING, "22:59", True),
    (EVENING, "23:00", False),
    (NIGHT, "21:59", False),                     # runs past midnight
    (NIGHT, "22:00", True),
    (NIGHT, "00:00", True),
    (NIGHT, "05:59", True),
    (NIGHT, "06:00", False),
    ({"enabled": True, "start": "09:00", "stop": "09:00"}, "03:00", True),
])
def test_schedule_allows(schedule, hhmm, lit):
    assert schedule_allows(schedule, at(hhmm)) is lit


class World:
    """A controllable clock: monotonic and wall time move together."""

    def __init__(self, wall: datetime, synced: bool = True):
        self.mono = 1000.0
        self.wall = wall.timestamp()
        self.synced = synced

    def advance(self, seconds: float):
        self.mono += seconds
        self.wall += seconds

    def control(self, schedule=None, tz="Europe/Amsterdam") -> SignControl:
        return SignControl(ZoneInfo(tz), schedule, monotonic=lambda: self.mono,
                           wall=lambda: self.wall, clock_ok=lambda now: self.synced)


def local(hhmm: str, tz="Europe/Amsterdam") -> datetime:
    return datetime(2026, 12, 2, int(hhmm[:2]), int(hhmm[3:]), tzinfo=ZoneInfo(tz))


def test_sign_runs_around_the_clock_by_default():
    """SPEC: always on, 24/7. The code used to default to 18:00-23:00."""
    for hhmm in ("00:00", "04:30", "12:00", "23:59"):
        sign = World(local(hhmm)).control()
        assert sign.enabled() and sign.frame()[0] is True


def test_frame_is_the_hammer_animation_on_its_own_clock():
    world = World(local("12:00"))
    sign = world.control()
    for elapsed in (0.5, 1.45, 1.8, 2.3, 2.8, 3.05):
        world.mono = 1000.0 + elapsed
        assert sign.frame() == animation.sign_frame(elapsed)


def test_schedule_switches_the_sign_off_outside_its_hours():
    world = World(local("17:59"))
    sign = world.control(EVENING)
    assert sign.frame() == ALL_OFF
    world.advance(120)
    assert sign.frame()[0] is True
    world.advance(5 * 3600)
    assert sign.frame() == ALL_OFF


def test_schedule_uses_the_configured_time_zone():
    moment = datetime(2026, 12, 2, 17, 30, tzinfo=timezone.utc)  # 18:30 in Amsterdam
    assert World(moment).control(EVENING, tz="Europe/Amsterdam").enabled()
    assert not World(moment).control(EVENING, tz="UTC").enabled()


def test_without_a_trustworthy_clock_the_sign_is_on():
    world = World(local("03:00"), synced=False)
    sign = world.control(EVENING)
    assert sign.enabled(), "V18: unsynced clock means the defined default, on"
    world.synced = True
    world.advance(2)
    assert not sign.enabled()


def test_override_beats_the_schedule_and_runs_out():
    world = World(local("03:00"))
    sign = world.control(EVENING)
    assert not sign.enabled()
    sign.set_override(True)
    assert sign.enabled() and sign.override() == (True, OVERRIDE_TTL)
    world.advance(OVERRIDE_TTL - 10)
    assert sign.enabled() and sign.override()[1] == pytest.approx(10)
    world.advance(20)
    assert sign.override() is None and not sign.enabled()

    world = World(local("20:00"))
    sign = world.control(EVENING)
    sign.set_override(False, seconds=600)
    assert sign.frame() == ALL_OFF
    world.advance(601)
    assert sign.enabled()


def test_override_is_never_longer_than_an_hour():
    world = World(local("12:00"))
    sign = world.control()
    sign.set_override(False, seconds=10 * OVERRIDE_TTL)
    assert sign.override()[1] == OVERRIDE_TTL


def test_override_survives_a_wall_clock_jump():
    """The override is timed on the monotonic clock: the first time sync
    after boot must not end it (or stretch it)."""
    world = World(local("12:00"))
    sign = world.control()
    sign.set_override(False)
    world.wall += 30 * 86400
    world.mono += 5
    assert not sign.enabled()


def test_a_new_schedule_takes_effect_at_once():
    world = World(local("12:00"))
    sign = world.control()
    assert sign.enabled()
    sign.set_schedule(EVENING)
    assert not sign.enabled() and sign.schedule == EVENING
    sign.set_schedule(None)
    assert sign.enabled()


def test_clock_synced(tmp_path, monkeypatch):
    plausible = scheduler.CLOCK_FLOOR + 86400
    monkeypatch.setattr(scheduler, "_TIMESYNC_DIR", tmp_path / "absent")
    assert not clock_synced(0), "1970 is never right"
    assert not clock_synced(scheduler.CLOCK_FLOOR - 1)
    assert clock_synced(plausible), "no timesyncd: a plausible date is trusted"
    monkeypatch.setattr(scheduler, "_TIMESYNC_DIR", tmp_path)
    assert not clock_synced(plausible), "timesyncd runs but has not synced yet"
    (tmp_path / "synchronized").touch()
    assert clock_synced(plausible)
    assert not clock_synced(0)

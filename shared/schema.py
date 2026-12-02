"""Lichtfabriek MQTT topics and message shapes, with strict validation.

Both ends validate with this module (V2), so the safety caps (V14) are the
same in the console and on the Pi. Every validator raises ValueError and
nothing else, whatever it is given; unknown keys are refused rather than
ignored.

Topics, under a configurable prefix (default `lichtfabriek`):

    <prefix>/pattern/set     console -> Pi, retained
        {pattern_id, pattern_hash, steps: [{duration_s, cubes}, ...]}
        {pattern_id, pattern_hash, primitive, params}   legacy, one step (V22)
        {default: true}                                 back to the default show
    <prefix>/sign/set        console -> Pi, not retained (a momentary command)
        {on: bool}
    <prefix>/sign/schedule   console -> Pi, retained
        {schedule: {enabled, start: "HH:MM", stop: "HH:MM"}}
    <prefix>/status          Pi -> console, retained heartbeat

A step is `{duration_s, cubes: {"0": spec | null, "1": ..., "2": ...}}` with
spec = `{primitive, params}`. Cube 0 is the topmost tank (V24). A cube that
is null or missing keeps what it showed in the previous step (V21).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from shared.animation import (
    MAX_BRIGHTNESS,
    MAX_SEED,
    MAX_SPEED,
    MIN_COLORS,
    MIN_SPEED,
    NUM_CUBES,
)
from shared.animation import PRIMITIVES as _TABLE

PRIMITIVES = frozenset(_TABLE)

# Safety caps (V14). Speed and brightness limits live with the primitives.
MAX_MESSAGE_BYTES = 8192
MAX_COLORS = 16
MAX_STEPS = 20
MIN_STEP_DURATION = 0.5
MAX_TOTAL_DURATION = 600.0
LEGACY_STEP_DURATION = 60.0

DEFAULT_TOPIC_PREFIX = "lichtfabriek"

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PREFIX_RE = re.compile(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CUBE_KEYS = tuple(str(i) for i in range(NUM_CUBES))
_PARAM_KEYS = {"speed", "brightness", "offset", "seed", "colors"}


# ---- topics ----

@dataclass(frozen=True)
class Topics:
    prefix: str

    @property
    def pattern_set(self) -> str:
        return f"{self.prefix}/pattern/set"

    @property
    def sign_set(self) -> str:
        return f"{self.prefix}/sign/set"

    @property
    def sign_schedule(self) -> str:
        return f"{self.prefix}/sign/schedule"

    @property
    def status(self) -> str:
        return f"{self.prefix}/status"

    @property
    def inbound(self) -> tuple[str, ...]:
        """What the Pi subscribes to."""
        return (self.pattern_set, self.sign_set, self.sign_schedule)


def check_topic_prefix(prefix: str, name: str = "MQTT_TOPIC_PREFIX") -> None:
    if (not isinstance(prefix, str) or len(prefix) > 64
            or not _PREFIX_RE.match(prefix)):
        raise ValueError(
            f"{name} must be 1-64 characters of A-Z a-z 0-9 _ - in levels "
            f"separated by '/', got {prefix!r}")


def topics(prefix: str = DEFAULT_TOPIC_PREFIX) -> Topics:
    check_topic_prefix(prefix)
    return Topics(prefix)


# ---- small checks ----

def _number(value, what: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number")
    if not lo <= value <= hi:  # also refuses NaN
        raise ValueError(f"{what} must be between {lo} and {hi}")
    return float(value)


def _only_keys(obj: dict, allowed, what: str) -> None:
    for key in obj:
        if key not in allowed:
            raise ValueError(f"{what} has an unknown field {key!r}")


def _object(value, what: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    return value


def _ident(value, what: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise ValueError(f"{what} must be 1-64 characters of A-Z a-z 0-9 _ -")
    return value


# ---- patterns ----

def _channel(value) -> int | float:
    value = _number(value, "a color channel", 0, 255)
    return int(value) if value.is_integer() else value


def canonical_params(primitive: str, params) -> dict:
    """Validate one primitive's params and return a clean copy."""
    if primitive not in PRIMITIVES:
        raise ValueError(f"unknown primitive {primitive!r}")
    params = _object(params, "params")
    _only_keys(params, _PARAM_KEYS, "params")
    out: dict = {}
    if "speed" in params:
        out["speed"] = _number(params["speed"], "params.speed", MIN_SPEED, MAX_SPEED)
    if "brightness" in params:
        out["brightness"] = _number(
            params["brightness"], "params.brightness", 0.0, MAX_BRIGHTNESS)
    if "offset" in params:
        out["offset"] = _number(params["offset"], "params.offset", 0.0, 1.0)
    if "seed" in params:
        seed = params["seed"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("params.seed must be a whole number")
        if not 0 <= seed <= MAX_SEED:
            raise ValueError(f"params.seed must be between 0 and {MAX_SEED}")
        out["seed"] = seed
    if "colors" in params:
        colors = params["colors"]
        if not isinstance(colors, list) or not colors:
            raise ValueError("params.colors must be a non-empty list")
        if len(colors) > MAX_COLORS:
            raise ValueError(
                f"params.colors has {len(colors)} colors, the limit is {MAX_COLORS}")
        minimum = MIN_COLORS.get(_TABLE[primitive].get("colors"), 1)
        if len(colors) < minimum:
            raise ValueError(
                f"primitive {primitive!r} needs at least {minimum} colors, "
                f"got {len(colors)}")
        clean = []
        for color in colors:
            if not isinstance(color, list) or len(color) != 3:
                raise ValueError("each color must be [r, g, b] with values 0-255")
            clean.append([_channel(c) for c in color])
        out["colors"] = clean
    return out


def _canonical_spec(spec, what: str) -> dict | None:
    if spec is None:
        return None
    spec = _object(spec, what)
    _only_keys(spec, ("primitive", "params"), what)
    primitive = spec.get("primitive")
    if not isinstance(primitive, str) or primitive not in PRIMITIVES:
        raise ValueError(f"{what}.primitive is unknown: {primitive!r}")
    return {"primitive": primitive,
            "params": canonical_params(primitive, spec.get("params", {}))}


def canonical_steps(steps) -> list[dict]:
    """Validate a list of steps (per-step caps and sequence bounds, V14) and
    return the canonical form: float durations, all three cubes present."""
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"too many steps ({len(steps)}, the limit is {MAX_STEPS})")
    out = []
    total = 0.0
    for i, step in enumerate(steps):
        what = f"steps[{i}]"
        step = _object(step, what)
        _only_keys(step, ("duration_s", "cubes"), what)
        duration = _number(step.get("duration_s"), f"{what}.duration_s",
                           MIN_STEP_DURATION, MAX_TOTAL_DURATION)
        cubes = _object(step.get("cubes"), f"{what}.cubes")
        if not cubes:
            raise ValueError(f"{what}.cubes is empty")
        _only_keys(cubes, _CUBE_KEYS, f"{what}.cubes")
        out.append({
            "duration_s": duration,
            "cubes": {key: _canonical_spec(cubes.get(key), f"{what}.cubes.{key}")
                      for key in _CUBE_KEYS},
        })
        total += duration
    if total > MAX_TOTAL_DURATION:
        raise ValueError(
            f"total sequence too long ({total:.1f} s, the limit is "
            f"{MAX_TOTAL_DURATION:.0f} s)")
    return out


def pattern_hash(steps: list[dict]) -> str:
    """Content hash of canonical steps: the same pattern always hashes the
    same. The Pi logs it next to the pattern id (V19)."""
    blob = json.dumps(steps, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def normalize_pattern(msg) -> dict:
    """Validate a pattern/set message and return its canonical form:
    `{"default": True}` or `{"pattern_id", "pattern_hash", "steps"}`."""
    msg = _object(msg, "pattern message")
    if "default" in msg:
        if msg["default"] is not True or len(msg) != 1:
            raise ValueError("a default-show message must be exactly {default: true}")
        return {"default": True}
    if "steps" in msg:
        _only_keys(msg, ("pattern_id", "pattern_hash", "steps"), "pattern message")
        steps = canonical_steps(msg["steps"])
    else:
        # legacy single-primitive form: one step, all cubes (V22)
        _only_keys(msg, ("pattern_id", "pattern_hash", "primitive", "params"),
                   "pattern message")
        spec = _canonical_spec(
            {"primitive": msg.get("primitive"), "params": msg.get("params", {})},
            "pattern message")
        steps = [{"duration_s": LEGACY_STEP_DURATION,
                  "cubes": {key: spec for key in _CUBE_KEYS}}]
    return {
        "pattern_id": _ident(msg.get("pattern_id"), "pattern_id"),
        "pattern_hash": _ident(msg.get("pattern_hash"), "pattern_hash"),
        "steps": steps,
    }


# ---- sign ----

def validate_sign_set(msg) -> dict:
    msg = _object(msg, "sign/set message")
    _only_keys(msg, ("on",), "sign/set message")
    if not isinstance(msg.get("on"), bool):
        raise ValueError("sign/set needs a boolean 'on'")
    return {"on": msg["on"]}


def canonical_schedule(schedule) -> dict:
    """Validate a sign schedule: lit from `start` to `stop` (local time, may
    run past midnight) when `enabled`; a disabled schedule means always on."""
    schedule = _object(schedule, "schedule")
    _only_keys(schedule, ("enabled", "start", "stop"), "schedule")
    enabled = schedule.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("schedule.enabled must be true or false")
    out = {"enabled": enabled}
    for key in ("start", "stop"):
        value = schedule.get(key)
        if not isinstance(value, str) or not _HHMM_RE.match(value):
            raise ValueError(f"schedule.{key} must be a time HH:MM (00:00-23:59)")
        out[key] = value
    return out


def validate_sign_schedule(msg) -> dict:
    msg = _object(msg, "sign/schedule message")
    _only_keys(msg, ("schedule",), "sign/schedule message")
    return {"schedule": canonical_schedule(msg.get("schedule"))}

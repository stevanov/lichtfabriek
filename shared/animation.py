"""Lichtfabriek animation model: the single source for what the cubes show.

Everything the Pi renders and the console previews is defined here:

- `PRIMITIVES`: the primitive table (kind, base timing, default colors),
- `evaluate`: one primitive at animation time `t`,
- `compile_steps` / `render`: a whole pattern (sequence of steps, V21),
- `FlashGuard`: the last-line flash limiter on the light output (V14),
- `sign_frame`: the fixed hammer animation of the sign.

`console/static/viz.js` is the JavaScript twin of this module. It holds the
same evaluator code but no numbers of its own: the console hands it
`export_table()`, and tests run both implementations on the same inputs
(V23). Change the two files together.

Speed and timing (V14). `speed` is a uniform multiplier, 1.0 = normal pace,
limited to MIN_SPEED..MAX_SPEED. Each primitive has a base `cycle` in seconds
at speed 1, chosen so that at MAX_SPEED it still makes at most 2.5 flashes
per second: no clamp, so no dead range at the top of the speed slider.
`offset` shifts the phase by a fraction of one cycle (0..1).
"""

from __future__ import annotations

import math

NUM_CUBES = 3
MIN_SPEED = 0.01
MAX_SPEED = 3.0
MAX_BRIGHTNESS = 1.0
MAX_SEED = 2**31 - 1

# LED output is gamma-corrected: a primitive value v (0..1, as on a screen)
# becomes the duty cycle v ** gamma. Flash limits are measured on that light.
DEFAULT_GAMMA = 2.2

# A flash is a pair of opposing luminance changes of at least FLASH_THRESHOLD
# (of full white). No more than three in any second: at most
# FLASH_MAX_REVERSALS such changes per FLASH_WINDOW seconds.
FLASH_THRESHOLD = 0.10
FLASH_WINDOW = 1.0
FLASH_MAX_REVERSALS = 6

_WHITE = [255, 255, 255]
_RED = [255, 0, 0]
_GREEN = [0, 255, 0]
_BLUE = [0, 0, 255]

# name -> descriptor. Insertion order is the order the editor lists them in.
#   kind     evaluator (see _KINDS)
#   cycle    seconds at speed 1: one full cycle (hue, sine, glow, blink) or
#            one slot (alternate, breathe, fade, jump, twinkle, flicker)
#   colors   how params.colors is used: "one", "two", "many" or absent (unused)
#   palette  default colors when params.colors is not given
PRIMITIVES: dict[str, dict] = {
    "static": {"kind": "solid", "colors": "one", "palette": [_WHITE],
               "brightness": 0.5},
    "rainbow": {"kind": "hue", "cycle": 2.0},
    "huesweep": {"kind": "hue", "cycle": 5.0},
    "pulse": {"kind": "breathe", "cycle": 1.2, "colors": "many",
              "palette": [_RED, _GREEN, _BLUE]},
    "fade": {"kind": "fade", "cycle": 0.6, "colors": "many",
             "palette": [_RED, _GREEN, _BLUE]},
    "sine": {"kind": "sine", "cycle": 2.5, "colors": "two",
             "palette": [_RED, _BLUE]},
    "holiday": {"kind": "glow", "cycle": 2.0, "seeded": True,
                "color": [255, 230, 102]},
    "fire": {"kind": "flicker", "cycle": 0.6, "seeded": True,
             "color": [255, 89, 13]},
    "random": {"kind": "jump", "cycle": 0.6, "seeded": True},
    "sparkle": {"kind": "twinkle", "cycle": 0.6, "seeded": True,
                "colors": "many", "density": 0.2,
                "palette": [_WHITE, _RED, _BLUE, [255, 255, 0], _GREEN]},
    "strobe": {"kind": "blink", "cycle": 1.2, "duty": 0.5, "colors": "one",
               "palette": [_WHITE]},
    "chase": {"kind": "blink", "cycle": 1.2, "duty": 1.0 / 3.0,
              "colors": "one", "palette": [_WHITE]},
    "knight": {"kind": "blink", "cycle": 1.2, "duty": 0.25, "colors": "one",
               "palette": [_WHITE]},
    "police": {"kind": "alternate", "cycle": 0.6, "colors": "many",
               "palette": [_RED, _BLUE]},
    "off": {"kind": "off"},
}

MIN_COLORS = {"two": 2}  # by `colors` mode; every other mode needs at least 1

# Kinds whose `cycle` is one slot holding at most one luminance reversal; the
# others complete one flash (two reversals) per cycle. Used by the table check.
SLOT_KINDS = ("alternate", "fade", "jump", "twinkle", "flicker")
STILL_KINDS = ("solid", "off")

_BLACK = [0.0, 0.0, 0.0]
_TWO_PI = 2.0 * math.pi
_M32 = 0xFFFFFFFF


# ---- helpers (mirrored one to one in viz.js) ----

def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _frac(x: float) -> float:
    return x - math.floor(x)


def _mix32(x: int) -> int:
    x ^= x >> 16
    x = (x * 0x7FEB352D) & _M32
    x ^= x >> 15
    x = (x * 0x846CA68B) & _M32
    x ^= x >> 16
    return x


def rnd(seed: int, k: int, stream: int) -> float:
    """Deterministic uniform value in [0, 1) for slot `k` of a seeded
    primitive. A hash, not a generator: every slot is independent, so there
    is no period and no visible lattice."""
    h = _mix32((seed ^ 0x9E3779B9) & _M32)
    h = _mix32(h ^ (k & _M32))
    h = _mix32(h ^ ((stream * 0x85EBCA6B) & _M32))
    return h / 4294967296.0


def _hsv(h: float, v: float) -> list[float]:
    """Fully saturated hue h (0..1) at value v."""
    h6 = h * 6.0
    f = h6 - math.floor(h6)
    q = 1.0 - f
    i = int(math.floor(h6)) % 6
    r, g, b = ((1.0, f, 0.0), (q, 1.0, 0.0), (0.0, 1.0, f),
               (0.0, q, 1.0), (f, 0.0, 1.0), (1.0, 0.0, q))[i]
    return [r * v, g * v, b * v]


def _scale(color, k: float) -> list[float]:
    return [_clamp(color[0] / 255.0 * k, 0.0, 1.0),
            _clamp(color[1] / 255.0 * k, 0.0, 1.0),
            _clamp(color[2] / 255.0 * k, 0.0, 1.0)]


def _bright(spec: dict, p: dict) -> float:
    return _clamp(p.get("brightness", spec.get("brightness", 1.0)),
                  0.0, MAX_BRIGHTNESS)


def _palette(spec: dict, p: dict):
    colors = p.get("colors")
    return colors if colors else spec["palette"]


def _phase(spec: dict, t: float, p: dict, n: int = 1) -> float:
    """Animation position in cycles (unbounded), offset included."""
    speed = _clamp(p.get("speed", 1.0), MIN_SPEED, MAX_SPEED)
    offset = p.get("offset", 0.0)
    return t * speed / (spec["cycle"] * n) + (offset - math.floor(offset))


def _swell(w: float) -> float:
    """0 -> 1 -> 0 over one cycle, starting dark."""
    return 0.5 - 0.5 * math.cos(_TWO_PI * w)


# ---- evaluators: (spec, t, params) -> [r, g, b] in 0..1 ----

def _k_off(spec, t, p):
    return list(_BLACK)


def _k_solid(spec, t, p):
    return _scale(_palette(spec, p)[0], _bright(spec, p))


def _k_hue(spec, t, p):
    return _hsv(_frac(_phase(spec, t, p)), _bright(spec, p))


def _k_blink(spec, t, p):
    if _frac(_phase(spec, t, p)) < spec["duty"]:
        return _scale(_palette(spec, p)[0], _bright(spec, p))
    return list(_BLACK)


def _k_alternate(spec, t, p):
    pal = _palette(spec, p)
    n = len(pal)
    u = _frac(_phase(spec, t, p, n)) * n
    return _scale(pal[min(n - 1, int(math.floor(u)))], _bright(spec, p))


def _k_breathe(spec, t, p):
    pal = _palette(spec, p)
    n = len(pal)
    u = _frac(_phase(spec, t, p, n)) * n
    i = math.floor(u)
    return _scale(pal[min(n - 1, int(i))], _bright(spec, p) * _swell(u - i))


def _k_fade(spec, t, p):
    pal = _palette(spec, p)
    n = len(pal)
    u = _frac(_phase(spec, t, p, n)) * n
    i = math.floor(u)
    f = u - i
    a = pal[min(n - 1, int(i))]
    b = pal[(min(n - 1, int(i)) + 1) % n]
    return _scale([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f,
                   a[2] + (b[2] - a[2]) * f], _bright(spec, p))


def _k_sine(spec, t, p):
    pal = _palette(spec, p)
    if len(pal) < 2:
        pal = spec["palette"]
    a, b = pal[0], pal[1]
    m = _swell(_frac(_phase(spec, t, p)))
    return _scale([a[0] + (b[0] - a[0]) * m, a[1] + (b[1] - a[1]) * m,
                   a[2] + (b[2] - a[2]) * m], _bright(spec, p))


def _k_glow(spec, t, p):
    level = 0.7 + 0.3 * rnd(p.get("seed", 0), 0, 0)
    return _scale(spec["color"],
                  _bright(spec, p) * level * _swell(_frac(_phase(spec, t, p))))


def _k_jump(spec, t, p):
    k = int(math.floor(_phase(spec, t, p)))
    return _hsv(rnd(p.get("seed", 0), k, 0), _bright(spec, p))


def _k_twinkle(spec, t, p):
    seed = p.get("seed", 0)
    k = int(math.floor(_phase(spec, t, p)))
    if rnd(seed, k, 0) >= spec["density"]:
        return list(_BLACK)
    pal = _palette(spec, p)
    n = len(pal)
    return _scale(pal[min(n - 1, int(math.floor(rnd(seed, k, 1) * n)))],
                  _bright(spec, p))


def _k_flicker(spec, t, p):
    """Candle flicker: a slow level per slot (smooth, so at most one
    reversal per slot) plus a fast shimmer too small to count as a flash."""
    seed = p.get("seed", 0)
    x = _phase(spec, t, p)
    k = math.floor(x)
    f = x - k
    s = f * f * (3.0 - 2.0 * f)
    a0 = 0.5 + 0.45 * rnd(seed, int(k), 0)
    a1 = 0.5 + 0.45 * rnd(seed, int(k) + 1, 0)
    y = x * 4.0
    k2 = math.floor(y)
    f2 = y - k2
    s2 = f2 * f2 * (3.0 - 2.0 * f2)
    b0 = (rnd(seed, int(k2), 1) - 0.5) * 0.1
    b1 = (rnd(seed, int(k2) + 1, 1) - 0.5) * 0.1
    level = _clamp(a0 + (a1 - a0) * s + b0 + (b1 - b0) * s2, 0.0, 1.0)
    return _scale(spec["color"], _bright(spec, p) * level)


_KINDS = {
    "off": _k_off, "solid": _k_solid, "hue": _k_hue, "blink": _k_blink,
    "alternate": _k_alternate, "breathe": _k_breathe, "fade": _k_fade,
    "sine": _k_sine, "glow": _k_glow, "jump": _k_jump,
    "twinkle": _k_twinkle, "flicker": _k_flicker,
}


def evaluate(name: str, t: float, params: dict) -> list[float]:
    """Color [r, g, b] (0..1, before gamma) of primitive `name` at time `t`."""
    spec = PRIMITIVES[name]
    return _KINDS[spec["kind"]](spec, t, params)


# ---- sequences (V21) ----

class Sequence:
    """A compiled pattern: immutable, safe to hand to another thread."""

    __slots__ = ("starts", "total", "cubes")

    def __init__(self, starts, total, cubes):
        self.starts = starts  # start time of each step within the loop
        self.total = total    # loop length in seconds
        self.cubes = cubes    # per cube, per step: (spec | None, anchor | None)


def _spec_key(spec) -> tuple | None:
    if spec is None:
        return None
    p = spec.get("params") or {}
    return (spec["primitive"], p.get("speed"), p.get("brightness"),
            p.get("offset"), p.get("seed"), p.get("colors"))


def compile_steps(steps: list[dict]) -> Sequence:
    """Compile validated steps.

    Per cube and step this resolves which primitive is showing (a cube not
    named in a step keeps the previous step's, starting from off at step 0)
    and where its animation clock started. The clock runs on, uninterrupted,
    for as long as the cube keeps the same primitive and params, across step
    boundaries and across the loop wrap. A cube that never changes runs on
    the pattern clock forever, so a one-step rainbow never snaps back.
    """
    n = len(steps)
    starts = []
    total = 0.0
    for step in steps:
        starts.append(total)
        total += step["duration_s"]
    cubes = []
    for c in range(NUM_CUBES):
        effective = []
        current = None
        for step in steps:
            spec = step["cubes"].get(str(c))
            if spec is not None:
                current = spec
            effective.append(current)
        keys = [_spec_key(spec) for spec in effective]
        same = [keys[i] == keys[i - 1] for i in range(n)]
        unchanging = all(same)
        row = []
        for i in range(n):
            if unchanging:
                row.append((effective[i], None))
                continue
            j = i
            while same[j]:
                j = (j - 1) % n
            row.append((effective[i], starts[j]))
        cubes.append(tuple(row))
    return Sequence(tuple(starts), total, tuple(cubes))


def render(seq: Sequence, t: float) -> list[list[float]]:
    """Colors of the three cubes at pattern time `t` (seconds since start)."""
    tt = t - math.floor(t / seq.total) * seq.total
    i = len(seq.starts) - 1
    while i > 0 and seq.starts[i] > tt:
        i -= 1
    out = []
    for row in seq.cubes:
        spec, anchor = row[i]
        if spec is None:
            out.append(list(_BLACK))
            continue
        if anchor is None:
            ta = t
        else:
            ta = tt - anchor
            if ta < 0:
                ta += seq.total
        out.append(evaluate(spec["primitive"], ta, spec.get("params") or {}))
    return out


# ---- light output: gamma + flash guard (V14) ----

def to_linear(color, gamma: float = DEFAULT_GAMMA) -> list[float]:
    """Primitive color (0..1) -> light output / duty cycle (0..1)."""
    return [_clamp(c, 0.0, 1.0) ** gamma for c in color]


def luminance(linear) -> float:
    """Relative luminance of a linear-light color."""
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


class FlashGuard:
    """Holds a cube's output when it would flash more than three times a
    second.

    Every primitive stays well under the limit on its own; this guard exists
    for what validation cannot rule out, such as short steps that cut
    flashing primitives together. Per cube it tracks large luminance changes
    of alternating direction and allows FLASH_MAX_REVERSALS of them per
    FLASH_WINDOW seconds. One change too many is not shown: the cube keeps
    its previous output until the budget frees up.
    """

    def __init__(self, cubes: int = NUM_CUBES):
        self._state = [[0, 0.0, None, []] for _ in range(cubes)]
        self.holds = 0

    def filter(self, index: int, lum: float, value, now: float):
        """Return what cube `index` may show at time `now`: `value` (whose
        luminance is `lum`) or the value it showed before."""
        state = self._state[index]
        direction, extreme, shown, times = state
        if shown is None:
            state[1] = lum
            state[2] = value
            return value
        delta = lum - extreme
        if direction != 0 and delta * direction >= 0:
            state[1] = lum
        elif abs(delta) >= FLASH_THRESHOLD:
            while times and times[0] <= now - FLASH_WINDOW:
                times.pop(0)
            if len(times) >= FLASH_MAX_REVERSALS:
                self.holds += 1
                return shown
            times.append(now)
            state[0] = 1 if delta > 0 else -1
            state[1] = lum
        state[2] = value
        return value


# ---- sign: the fixed hammer animation ----

SIGN_OUTPUTS = ("anvil", "raised", "swing", "impact", "sparks")

# (phase, seconds, lit outputs). The anvil is always lit and one hammer pose
# is always lit, so the board never goes dark; after `rest` the hammer jumps
# straight back up.
SIGN_PHASES = (
    ("raised", 1.2, (0, 1)),
    ("swing", 0.5, (0, 2)),
    ("impact", 0.4, (0, 3)),
    ("sparks", 0.5, (0, 3, 4)),
    ("rest", 0.4, (0, 3)),
)


def _sign_cycle() -> float:
    total = 0.0
    for _, seconds, _ in SIGN_PHASES:
        total += seconds
    return total


SIGN_CYCLE = _sign_cycle()


def sign_phase(t: float) -> int:
    """Index into SIGN_PHASES at time `t`."""
    x = t - math.floor(t / SIGN_CYCLE) * SIGN_CYCLE
    end = 0.0
    for i, (_, seconds, _) in enumerate(SIGN_PHASES):
        end += seconds
        if x < end:
            return i
    return len(SIGN_PHASES) - 1


def sign_frame(t: float) -> list[bool]:
    """The five sign outputs [anvil, raised, swing, impact, sparks] at `t`."""
    lit = SIGN_PHASES[sign_phase(t)][2]
    return [i in lit for i in range(len(SIGN_OUTPUTS))]


# ---- export for the JavaScript twin ----

def export_table() -> dict:
    """Everything viz.js needs, as JSON-serializable data."""
    return {
        "limits": {
            "num_cubes": NUM_CUBES,
            "min_speed": MIN_SPEED,
            "max_speed": MAX_SPEED,
            "max_brightness": MAX_BRIGHTNESS,
            "gamma": DEFAULT_GAMMA,
            "flash_threshold": FLASH_THRESHOLD,
            "flash_window": FLASH_WINDOW,
            "flash_max_reversals": FLASH_MAX_REVERSALS,
        },
        "primitives": PRIMITIVES,
        "sign": {
            "outputs": list(SIGN_OUTPUTS),
            "phases": [[name, seconds, list(lit)]
                       for name, seconds, lit in SIGN_PHASES],
        },
    }

"""Tests for the animation model: primitives, sequences, sign (V21, V24, SPEC §C)."""

import json
import math
import random

import pytest

from shared import animation, schema
from shared.animation import PRIMITIVES, evaluate

MOVING = [n for n, s in PRIMITIVES.items() if s["kind"] not in animation.STILL_KINDS]
SEEDED = [n for n, s in PRIMITIVES.items() if s.get("seeded")]
WHITE = [255, 255, 255]


def close(a, b, tol=1e-9):
    return all(math.isclose(x, y, abs_tol=tol) for x, y in zip(a, b))


# ---- primitives ----

def test_every_primitive_gives_a_color_in_range():
    rng = random.Random(0)
    for name in PRIMITIVES:
        for _ in range(200):
            params = {"speed": rng.uniform(0.01, 3), "offset": rng.random(),
                      "brightness": rng.random(), "seed": rng.randint(0, 10**6)}
            color = evaluate(name, rng.uniform(0, 10000), params)
            assert len(color) == 3
            assert all(isinstance(c, float) and 0.0 <= c <= 1.0 for c in color), name


def test_off_and_static():
    assert evaluate("off", 5.0, {"brightness": 1.0}) == [0.0, 0.0, 0.0]
    assert evaluate("static", 5.0, {}) == [0.5, 0.5, 0.5]  # dim white by default
    assert evaluate("static", 0.0, {"colors": [[255, 0, 51]], "brightness": 1.0}) == [1.0, 0.0, 0.2]


@pytest.mark.parametrize("name", MOVING)
def test_speed_is_a_uniform_multiplier(name):
    """speed 2 shows at time t what speed 1 shows at 2t, for every primitive."""
    for t in (0.0, 0.3, 1.7, 12.5):
        assert evaluate(name, t, {"speed": 2.0}) == evaluate(name, 2 * t, {"speed": 1.0})
        assert evaluate(name, t, {"speed": 0.5}) == evaluate(name, t / 2, {})


@pytest.mark.parametrize("name", sorted(PRIMITIVES))
def test_offset_of_a_full_cycle_changes_nothing(name):
    for t in (0.1, 0.7, 1.3, 55.5):
        assert evaluate(name, t, {"offset": 1.0}) == evaluate(name, t, {"offset": 0.0})


def test_brightness_scales_and_is_capped():
    for name in ("rainbow", "strobe", "fire", "random"):
        full = evaluate(name, 0.1, {"brightness": 1.0})
        half = evaluate(name, 0.1, {"brightness": 0.5})
        assert close(half, [c / 2 for c in full])
        assert evaluate(name, 0.1, {"brightness": 7}) == full


def test_strobe_timing():
    assert evaluate("strobe", 0.0, {})[0] == 1.0      # starts lit
    assert evaluate("strobe", 0.59, {})[0] == 1.0     # 1.2 s cycle, half on
    assert evaluate("strobe", 0.61, {})[0] == 0.0
    assert evaluate("strobe", 1.21, {})[0] == 1.0
    fast = {"speed": animation.MAX_SPEED}             # 0.4 s cycle: 2.5 Hz
    assert evaluate("strobe", 0.19, fast)[0] == 1.0
    assert evaluate("strobe", 0.21, fast)[0] == 0.0
    assert evaluate("strobe", 0.0, {"offset": 0.5})[0] == 0.0


def test_staggered_chase_lights_one_cube_at_a_time():
    """The documented use: offsets 0 / 0.33 / 0.66 make the light run."""
    offsets = (0.0, 1 / 3, 2 / 3)
    order = []
    for i in range(240):
        t = (i + 0.5) / 100  # between the switching moments
        lit = [c for c, off in enumerate(offsets)
               if evaluate("chase", t, {"offset": off})[0] > 0]
        assert len(lit) == 1, f"t={t}: {lit}"
        if not order or order[-1] != lit[0]:
            order.append(lit[0])
    assert order[:4] == [0, 2, 1, 0]


def test_knight_is_lit_a_quarter_of_the_time():
    lit = sum(evaluate("knight", i / 1000 * 1.2, {})[0] > 0 for i in range(1000))
    assert lit == 250


def test_pulse_breathes_from_dark_and_changes_color_in_the_dark():
    colors = [[255, 0, 0], [0, 255, 0]]
    p = {"colors": colors}
    assert evaluate("pulse", 0.0, p) == [0.0, 0.0, 0.0]
    assert close(evaluate("pulse", 0.6, p), [1.0, 0.0, 0.0])    # peak of red
    assert close(evaluate("pulse", 1.8, p), [0.0, 1.0, 0.0])    # peak of green
    for t in (1.19, 1.21):                                      # the color change
        assert max(evaluate("pulse", t, p)) < 0.01


def test_fade_passes_through_every_palette_color():
    p = {"colors": [[255, 0, 0], [0, 255, 0], [0, 0, 255]]}
    assert close(evaluate("fade", 0.0, p), [1, 0, 0])
    assert close(evaluate("fade", 0.3, p), [0.5, 0.5, 0])
    assert close(evaluate("fade", 0.6, p), [0, 1, 0])
    assert close(evaluate("fade", 1.2, p), [0, 0, 1])
    assert close(evaluate("fade", 1.5, p), [0.5, 0, 0.5])       # and back to red
    assert evaluate("fade", 0.4, {"colors": [WHITE]}) == [1.0, 1.0, 1.0]


def test_sine_swings_between_its_two_colors():
    p = {"colors": [[255, 0, 0], [0, 0, 255]]}
    assert close(evaluate("sine", 0.0, p), [1, 0, 0])
    assert close(evaluate("sine", 1.25, p), [0, 0, 1])
    assert close(evaluate("sine", 2.5, p), [1, 0, 0])


def test_police_alternates_its_colors():
    assert evaluate("police", 0.1, {}) == [1.0, 0.0, 0.0]
    assert evaluate("police", 0.7, {}) == [0.0, 0.0, 1.0]
    three = {"colors": [[255, 0, 0], WHITE, [0, 0, 255]]}
    assert [evaluate("police", t, three) for t in (0.1, 0.7, 1.3)] == [
        [1.0, 0.0, 0.0], [1.0, 1.0, 1.0], [0.0, 0.0, 1.0]]


def test_rainbow_and_huesweep_cycle_the_hue():
    assert close(evaluate("rainbow", 0.0, {}), [1, 0, 0])
    assert close(evaluate("rainbow", 2 / 3, {}), [0, 1, 0])
    assert close(evaluate("rainbow", 4 / 3, {}), [0, 0, 1])
    assert close(evaluate("huesweep", 5 / 3, {}), [0, 1, 0])    # 2.5 x slower


def test_random_jumps_between_vivid_colors():
    colors = [tuple(evaluate("random", k * 0.6 + 0.3, {})) for k in range(200)]
    assert len(set(colors)) > 150
    assert all(max(c) == 1.0 and min(c) == 0.0 for c in colors)   # full saturation
    assert evaluate("random", 0.01, {}) == evaluate("random", 0.59, {})  # holds a slot


def test_sparkle_twinkles_in_palette_colors():
    lit = [tuple(evaluate("sparkle", k * 0.6 + 0.3, {})) for k in range(2000)]
    on = [c for c in lit if max(c) > 0]
    assert 0.15 < len(on) / len(lit) < 0.25                     # density 0.2
    assert len(set(on)) == 5                                    # the whole palette
    only = {tuple(evaluate("sparkle", k * 0.6 + 0.3, {"colors": [[255, 0, 255]]}))
            for k in range(300)}
    assert only == {(0.0, 0.0, 0.0), (1.0, 0.0, 1.0)}


def test_fire_is_a_smooth_warm_flicker():
    samples = [evaluate("fire", i / 120, {"seed": 3}) for i in range(120 * 20)]
    reds = [s[0] for s in samples]
    assert 0.44 <= min(reds) < 0.6 and 0.85 < max(reds) <= 1.0
    assert all(r > g > b for r, g, b in samples)
    assert max(abs(a - b) for a, b in zip(reds, reds[1:])) < 0.03   # no jumps
    hot = {"speed": animation.MAX_SPEED, "seed": 3}
    reds = [evaluate("fire", i / 120, hot)[0] for i in range(120 * 20)]
    assert max(abs(a - b) for a, b in zip(reds, reds[1:])) < 0.08


@pytest.mark.parametrize("name", SEEDED)
def test_seed_selects_a_repeatable_variation(name):
    t = [i * 0.37 for i in range(40)]
    a = [evaluate(name, x, {"seed": 1}) for x in t]
    assert a == [evaluate(name, x, {"seed": 1}) for x in t]
    assert a != [evaluate(name, x, {"seed": 2}) for x in t]


def test_rnd_has_no_lattice():
    """The LCG this replaces was seeded with consecutive slot numbers, so
    its 'random' values marched in fixed steps and sparkle repeated."""
    values = [animation.rnd(0, k, 0) for k in range(20000)]
    assert all(0.0 <= v < 1.0 for v in values)
    mean = sum(values) / len(values)
    assert abs(mean - 0.5) < 0.01
    steps = {round(b - a, 4) for a, b in zip(values, values[1:])}
    assert len(steps) > 10000, "successive values must not differ by a constant"
    lag1 = sum((a - mean) * (b - mean) for a, b in zip(values, values[1:])) / len(values)
    assert abs(lag1) < 0.003
    gaps, last = set(), None
    for k in range(20000):
        if animation.rnd(0, k, 0) < 0.2:
            if last is not None:
                gaps.add(k - last)
            last = k
    assert len(gaps) > 20, "sparkle flashes must not come at a few fixed gaps"
    assert animation.rnd(1, 5, 0) != animation.rnd(2, 5, 0) != animation.rnd(2, 5, 1)


# ---- sequences ----

def cube(primitive, **params):
    return {"primitive": primitive, "params": params}


def compile_(steps):
    return animation.compile_steps(schema.canonical_steps(steps))


RED = cube("static", colors=[[255, 0, 0]], brightness=1.0)
GREEN = cube("static", colors=[[0, 255, 0]], brightness=1.0)
BLUE = cube("static", colors=[[0, 0, 255]], brightness=1.0)


def test_steps_advance_and_loop():
    seq = compile_([
        {"duration_s": 3, "cubes": {"0": RED}},
        {"duration_s": 3, "cubes": {"0": GREEN}},
        {"duration_s": 3, "cubes": {"0": BLUE}},
    ])
    assert seq.total == 9.0 and seq.starts == (0.0, 3.0, 6.0)
    assert animation.render(seq, 0.5)[0] == [1.0, 0.0, 0.0]
    assert animation.render(seq, 3.0)[0] == [0.0, 1.0, 0.0]
    assert animation.render(seq, 7.0)[0] == [0.0, 0.0, 1.0]
    assert animation.render(seq, 9.5)[0] == [1.0, 0.0, 0.0]
    assert animation.render(seq, 9000 + 4.0)[0] == [0.0, 1.0, 0.0]


def test_unnamed_cubes_keep_the_previous_step_and_start_from_off():
    seq = compile_([
        {"duration_s": 2, "cubes": {"0": RED}},
        {"duration_s": 2, "cubes": {"1": BLUE}},
        {"duration_s": 2, "cubes": {"2": GREEN, "1": None}},
    ])
    off = [0.0, 0.0, 0.0]
    assert animation.render(seq, 1.0) == [[1.0, 0.0, 0.0], off, off]
    assert animation.render(seq, 3.0) == [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], off]
    assert animation.render(seq, 5.0) == [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]]
    # V21: after the loop wraps, step 0 starts from off again
    assert animation.render(seq, 7.0) == [[1.0, 0.0, 0.0], off, off]


def test_a_one_step_pattern_never_snaps_back():
    """The editor's default (one 5 s rainbow step) used to restart its hue
    at every loop."""
    seq = compile_([{"duration_s": 5, "cubes": {"0": cube("rainbow")}}])
    before, after = animation.render(seq, 4.999)[0], animation.render(seq, 5.001)[0]
    assert close(before, after, tol=0.01)
    assert close(animation.render(seq, 12.3)[0], evaluate("rainbow", 12.3, {}))


def test_a_kept_cube_runs_on_across_step_changes():
    sweep = cube("huesweep")
    seq = compile_([
        {"duration_s": 3, "cubes": {"0": sweep, "1": RED}},
        {"duration_s": 3, "cubes": {"1": BLUE}},            # cube 0 kept
        {"duration_s": 3, "cubes": {"0": sweep, "1": RED}}, # named again, unchanged
    ])
    for t in (2.999, 3.001, 5.999, 6.001, 8.999, 9.001, 100.0):
        assert close(animation.render(seq, t)[0], evaluate("huesweep", t, {}))


def test_a_changed_cube_starts_its_primitive_from_the_beginning():
    seq = compile_([
        {"duration_s": 2.5, "cubes": {"0": RED}},
        {"duration_s": 2.5, "cubes": {"0": cube("strobe")}},
    ])
    for loop in range(3):                       # every loop looks the same
        start = loop * 5.0 + 2.5
        assert animation.render(seq, start + 0.01)[0] == [1.0, 1.0, 1.0]
        assert animation.render(seq, start + 0.61)[0] == [0.0, 0.0, 0.0]
        assert animation.render(seq, start + 1.21)[0] == [1.0, 1.0, 1.0]


def test_a_run_that_wraps_the_loop_keeps_its_clock():
    pulse = cube("pulse")
    seq = compile_([
        {"duration_s": 1, "cubes": {"0": pulse}},
        {"duration_s": 1, "cubes": {"0": RED}},
        {"duration_s": 1, "cubes": {"0": pulse}},   # runs on into step 0
    ])
    # the pulse starts at t=2 of each loop and is 1.5 s old at t=0.5 of the next
    assert close(animation.render(seq, 2.25)[0], evaluate("pulse", 0.25, {}))
    assert close(animation.render(seq, 3.5)[0], evaluate("pulse", 1.5, {}))
    assert close(animation.render(seq, 0.5)[0], evaluate("pulse", 1.5, {}))


def test_compiled_sequence_is_immutable_data():
    seq = compile_([{"duration_s": 2, "cubes": {"0": RED}}])
    assert isinstance(seq.starts, tuple) and isinstance(seq.cubes, tuple)
    with pytest.raises(AttributeError):
        seq.extra = 1


# ---- sign ----

def test_sign_loop():
    """raised 1.2 s, swing 0.5 s, impact 0.4 s, sparks 0.5 s, rest 0.4 s."""
    assert animation.SIGN_CYCLE == pytest.approx(3.0)
    expect = [(0.5, [True, True, False, False, False]),    # hammer up
              (1.45, [True, False, True, False, False]),   # mid-swing
              (1.8, [True, False, False, True, False]),    # impact
              (2.3, [True, False, False, True, True]),     # impact + sparks
              (2.8, [True, False, False, True, False])]    # resting, sparks out
    for t, frame in expect:
        assert animation.sign_frame(t) == frame
        assert animation.sign_frame(t + 3 * 7) == frame
    assert animation.sign_frame(3.05) == expect[0][1]      # jumps straight back up


def test_sign_never_goes_dark():
    for i in range(3000):
        frame = animation.sign_frame(i / 250)
        assert frame[0], "the anvil is always lit"
        assert sum(frame[1:4]) == 1, "exactly one hammer pose is lit"


# ---- light output ----

def test_gamma_and_luminance():
    assert animation.to_linear([0.0, 0.5, 1.0]) == [0.0, 0.5 ** 2.2, 1.0]
    assert animation.to_linear([0.5, 2.0, -1.0], gamma=1.0) == [0.5, 1.0, 0.0]
    assert animation.luminance([1.0, 1.0, 1.0]) == pytest.approx(1.0)
    assert animation.luminance([0.0, 1.0, 0.0]) > animation.luminance([1.0, 0.0, 0.0])


def test_export_table_is_plain_json():
    table = json.loads(json.dumps(animation.export_table()))
    assert set(table["primitives"]) == set(PRIMITIVES)
    assert table["limits"]["max_speed"] == animation.MAX_SPEED
    assert [p[0] for p in table["sign"]["phases"]] == [
        "raised", "swing", "impact", "sparks", "rest"]
    assert table["primitives"]["chase"]["duty"] == 1 / 3


def test_sign_drawing_follows_the_same_timing():
    """docs/sign-layout.svg animates the loop; its keyframes are the phase
    boundaries of SIGN_PHASES (the figure used to run on its own 3.2 s)."""
    import re
    from pathlib import Path

    svg = (Path(__file__).resolve().parent.parent / "docs" / "sign-layout.svg").read_text()
    assert re.findall(r"animation:\w+ ([\d.]+)s", svg) == ["3", "3"]
    ends, total = [], 0.0
    for _, seconds, _ in animation.SIGN_PHASES:
        total += seconds
        ends.append(100 * total / animation.SIGN_CYCLE)
    swing = [float(x) for x in re.findall(r"([\d.]+)%\{transform", re.search(
        r"@keyframes sw\{(.*?)\}\}", svg).group(1) + "}")]
    sparks = [float(x) for x in re.findall(r"([\d.]+)%\{opacity", re.search(
        r"@keyframes sk\{(.*?)\}\}", svg).group(1) + "}")]
    assert swing == pytest.approx([0, ends[0], ends[1], 100], abs=0.01)
    assert sparks == pytest.approx([0, ends[2], ends[3], 100], abs=0.01)

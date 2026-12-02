"""V14: nothing the cubes show flashes more than three times a second.

Two layers, both tested here:

1. every primitive, at any speed the schema allows and with the worst colors
   a user could pick, stays under the limit on its own;
2. the flash guard holds the limit for whole patterns, including ones built
   to break it, and never touches a primitive that behaves.
"""

import random

import pytest

from flashmeter import large_changes, light, worst_window
from shared import animation, schema

BLACK, WHITE = [0, 0, 0], [255, 255, 255]

# the highest-contrast choices for each way a primitive uses colors
WORST_COLORS = {
    None: [None],
    "one": [None, [WHITE], [[255, 255, 0]]],
    "two": [None, [BLACK, WHITE], [WHITE, BLACK], [[255, 255, 0], [0, 0, 255]]],
    "many": [None, [BLACK, WHITE], [WHITE, BLACK, WHITE, BLACK], [WHITE],
             [[255, 255, 0], [0, 0, 255], WHITE]],
}
SPEEDS = (0.5, 1.0, 2.0, animation.MAX_SPEED)
MAX_CHANGES = animation.FLASH_MAX_REVERSALS


def variants(name):
    spec = animation.PRIMITIVES[name]
    for colors in WORST_COLORS[spec.get("colors")]:
        for seed in ((0, 7, 12345) if spec.get("seeded") else (None,)):
            params = {"brightness": 1.0, "offset": 0.37 if seed in (7, None) else 0.0}
            if colors:
                params["colors"] = colors
            if seed is not None:
                params["seed"] = seed
            yield params


def test_table_timing_leaves_room_under_the_limit():
    """At top speed a slot is at least 0.2 s (one luminance reversal per
    slot) and a full flash cycle at least 0.4 s: 2.5 flashes per second."""
    for name, spec in animation.PRIMITIVES.items():
        if spec["kind"] in animation.STILL_KINDS:
            continue
        fastest = spec["cycle"] / animation.MAX_SPEED
        minimum = 0.2 if spec["kind"] in animation.SLOT_KINDS else 0.4
        assert fastest >= minimum - 1e-12, f"{name}: {fastest:.3f} s at top speed"


@pytest.mark.parametrize("name", sorted(animation.PRIMITIVES))
def test_no_primitive_flashes_more_than_three_times_a_second(name):
    hz, seconds = 120, 20
    times = [i / hz for i in range(hz * seconds)]
    for speed in SPEEDS:
        for params in variants(name):
            params = dict(params, speed=speed)
            schema.canonical_params(name, params)
            changes = large_changes(
                (t, light(animation.evaluate(name, t, params))) for t in times)
            assert worst_window(changes) <= MAX_CHANGES, (name, params)
            assert len(changes) / 2 / seconds < 2.6, (name, params)


def test_speed_beyond_the_limit_changes_nothing():
    """The schema refuses speed > MAX_SPEED; the evaluator clamps it anyway."""
    for name in animation.PRIMITIVES:
        for t in (0.1, 0.77, 3.3):
            assert (animation.evaluate(name, t, {"speed": 50})
                    == animation.evaluate(name, t, {"speed": animation.MAX_SPEED}))


# ---- the guard ----

def frame_times(rng, seconds: float, fps: float = 30.0):
    """Frame times with the jitter of a busy Pi."""
    t = 0.0
    while t < seconds:
        yield t
        t += rng.uniform(0.8, 1.6) / fps


def shown_light(steps, times, guarded: bool):
    seq = animation.compile_steps(schema.canonical_steps(steps))
    guard = animation.FlashGuard()
    for t in times:
        linear = animation.to_linear(animation.render(seq, t)[0])
        lum = animation.luminance(linear)
        if guarded:
            lum = animation.luminance(guard.filter(0, lum, linear, t))
        yield t, lum


def cube0(primitive, **params):
    return {"0": {"primitive": primitive, "params": params}}


FAST = animation.MAX_SPEED
ADVERSARIAL = {
    # two strobes half a cycle apart, cut together every 0.53 s
    "phase-cut strobes": [
        {"duration_s": 0.53, "cubes": cube0("strobe", speed=FAST)},
        {"duration_s": 0.53, "cubes": cube0("strobe", speed=FAST, offset=0.5)},
    ],
    "restarting knight": [
        {"duration_s": 0.5, "cubes": cube0("knight", speed=FAST)},
        {"duration_s": 0.5, "cubes": cube0("knight", speed=FAST, offset=0.01)},
        {"duration_s": 0.5, "cubes": cube0("chase", speed=FAST, offset=0.7)},
    ],
    "strobe against white": [
        {"duration_s": 0.5, "cubes": cube0("strobe", speed=FAST, offset=0.5)},
        {"duration_s": 0.5, "cubes": cube0("static", brightness=1.0)},
        {"duration_s": 0.5, "cubes": cube0("police", speed=FAST, colors=[BLACK, WHITE])},
    ],
}


@pytest.mark.parametrize("label", sorted(ADVERSARIAL))
def test_guard_holds_the_limit_for_patterns_built_to_break_it(label):
    steps = ADVERSARIAL[label]
    times = list(frame_times(random.Random(label), 40))
    changes = large_changes(shown_light(steps, times, guarded=True))
    assert worst_window(changes) <= MAX_CHANGES


def test_the_adversarial_patterns_do_break_the_limit_unguarded():
    """Otherwise the test above would prove nothing."""
    worst = 0
    for label, steps in ADVERSARIAL.items():
        times = list(frame_times(random.Random(label), 40))
        worst = max(worst, worst_window(
            large_changes(shown_light(steps, times, guarded=False))))
    assert worst > MAX_CHANGES


def test_guard_holds_the_limit_for_random_fast_cuts():
    rng = random.Random(14)
    flashy = ["strobe", "chase", "knight", "police", "pulse", "fade", "sparkle",
              "random", "static", "off"]
    for _ in range(25):
        steps = []
        for _ in range(rng.randint(2, 8)):
            name = rng.choice(flashy)
            params = {"speed": FAST, "offset": rng.random(), "brightness": 1.0}
            if animation.PRIMITIVES[name].get("colors") == "many":
                params["colors"] = [BLACK, WHITE]
            steps.append({"duration_s": rng.uniform(0.5, 0.7),
                          "cubes": cube0(name, **params)})
        times = list(frame_times(rng, 30))
        changes = large_changes(shown_light(steps, times, guarded=True))
        assert worst_window(changes) <= MAX_CHANGES, steps


@pytest.mark.parametrize("name", sorted(animation.PRIMITIVES))
def test_guard_never_touches_a_single_primitive(name):
    """Even at top speed, worst colors and a jittery frame rate."""
    for params in variants(name):
        params = dict(params, speed=animation.MAX_SPEED)
        guard = animation.FlashGuard()
        for t in frame_times(random.Random(name), 30, fps=24):
            linear = animation.to_linear(animation.evaluate(name, t, params))
            guard.filter(0, animation.luminance(linear), linear, t)
        assert guard.holds == 0, (name, params)


def test_guard_passes_smooth_changes_and_holds_only_the_excess():
    guard = animation.FlashGuard(1)
    # a slow full-range ramp up and down is one flash: all of it passes
    ramp = [i / 100 for i in range(101)] + [1 - i / 100 for i in range(101)]
    assert [guard.filter(0, lum, lum, i / 30) for i, lum in enumerate(ramp)] == ramp
    assert guard.holds == 0
    # 15 on/off flashes per second: only six changes per second come through
    guard = animation.FlashGuard(1)
    samples = [(i / 30, float(i % 2)) for i in range(300)]
    shown = [(t, guard.filter(0, lum, lum, t)) for t, lum in samples]
    assert guard.holds > 0
    assert worst_window(large_changes(shown)) <= MAX_CHANGES

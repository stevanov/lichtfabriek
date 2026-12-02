"""Cross-language parity: shared/animation.py vs console/static/viz.js (V23).

The preview must show what the Pi renders. Both implementations get the same
table and the same randomly generated inputs, over the whole range the schema
allows (every primitive, speed 0.01-3, any offset, seeds, palettes, long
running times), plus whole sequences, the sign and the flash guard.

Needs node; skipped where it is not installed (CI has it).
"""

import json
import math
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from shared import animation, schema

DRIVER = Path(__file__).resolve().parent / "viz_driver.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="node is not installed")


def run_js(job: dict) -> dict:
    job = dict(job, table=animation.export_table())
    res = subprocess.run(["node", str(DRIVER)], input=json.dumps(job),
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, f"node failed: {res.stderr}"
    return json.loads(res.stdout)


def random_color(rng):
    return [rng.choice([0, 255, rng.randint(0, 255)]) for _ in range(3)]


def random_params(rng, name: str) -> dict:
    spec = animation.PRIMITIVES[name]
    params = {}
    if rng.random() < 0.9:
        params["speed"] = rng.choice([
            animation.MIN_SPEED, animation.MAX_SPEED, 1, 1.0,
            round(rng.uniform(animation.MIN_SPEED, animation.MAX_SPEED), 2),
            rng.uniform(animation.MIN_SPEED, animation.MAX_SPEED)])
    if rng.random() < 0.7:
        params["offset"] = rng.choice([0, 1, 0.5, 0.33, rng.random()])
    if rng.random() < 0.7:
        params["brightness"] = rng.choice([0, 1, rng.random()])
    if rng.random() < 0.7:
        params["seed"] = rng.choice([0, 1, animation.MAX_SEED,
                                     rng.randint(0, animation.MAX_SEED)])
    mode = spec.get("colors")
    if mode and rng.random() < 0.7:
        count = {"one": 1, "two": 2}.get(mode) or rng.randint(1, 5)
        params["colors"] = [random_color(rng) for _ in range(count)]
    return params


def random_time(rng) -> float:
    return rng.choice([0.0, rng.uniform(0, 3), rng.uniform(0, 600),
                       rng.uniform(0, 5e6), float(rng.randint(0, 100000))])


def close(a, b) -> bool:
    return len(a) == len(b) and all(
        math.isclose(x, y, abs_tol=1e-9) for x, y in zip(a, b))


def test_rnd_is_bit_identical():
    rng = random.Random(1)
    cases = [[rng.randint(0, animation.MAX_SEED),
              rng.choice([0, 1, -1, rng.randint(0, 10**6), rng.randint(0, 2**40),
                          2**32 - 1, 2**32, 2**32 + 1]),
              rng.randint(0, 3)] for _ in range(2000)]
    js = run_js({"rnd": cases})["rnd"]
    for case, value in zip(cases, js):
        assert animation.rnd(*case) == value, case


def test_every_primitive_matches_over_the_whole_range():
    rng = random.Random(2)
    cases = []
    for name in animation.PRIMITIVES:
        for _ in range(300):
            params = random_params(rng, name)
            schema.canonical_params(name, params)  # only inputs the schema allows
            cases.append([name, random_time(rng), params])
    js = run_js({"evaluate": cases})["evaluate"]
    drift = [(case, py, got) for case, got in zip(cases, js)
             if not close(py := animation.evaluate(*case), got)]
    assert not drift, f"{len(drift)} of {len(cases)} differ, first: {drift[0]}"


def random_steps(rng) -> list:
    specs = [{"primitive": name, "params": random_params(rng, name)}
             for name in rng.sample(sorted(animation.PRIMITIVES), 4)]
    steps = []
    for _ in range(rng.randint(1, 6)):
        cubes = {}
        for cube in "012":
            roll = rng.random()
            if roll < 0.45:
                cubes[cube] = rng.choice(specs)  # repeats: clocks that run on
            elif roll < 0.7:
                cubes[cube] = None
        if not cubes:
            cubes["0"] = None
        steps.append({"duration_s": rng.choice([0.5, 1, 2.5, rng.uniform(0.5, 20)]),
                      "cubes": cubes})
    return schema.canonical_steps(steps)


def test_sequences_match():
    rng = random.Random(3)
    cases = []
    for _ in range(150):
        steps = random_steps(rng)
        total = sum(s["duration_s"] for s in steps)
        times = [0.0, total, total * 3 + 0.25, rng.uniform(0, total),
                 rng.uniform(0, total * 50), rng.uniform(0, 1e6)]
        times += [sum(s["duration_s"] for s in steps[:i]) for i in range(len(steps))]
        cases.append([steps, times])
    js = run_js({"render": cases})["render"]
    for (steps, times), frames in zip(cases, js):
        seq = animation.compile_steps(steps)
        for t, frame in zip(times, frames):
            py = animation.render(seq, t)
            assert all(close(a, b) for a, b in zip(py, frame)), (steps, t, py, frame)


def test_sign_matches():
    rng = random.Random(4)
    times = [0.0, 1.2, 1.7, 2.1, 2.6, 3.0] + [rng.uniform(0, 1000) for _ in range(500)]
    js = run_js({"sign": times})["sign"]
    for t, frame in zip(times, js):
        assert animation.sign_frame(t) == frame, t


def test_flash_guard_matches():
    rng = random.Random(5)
    runs = []
    for _ in range(40):
        now, lum, samples = 0.0, rng.random(), []
        for _ in range(400):
            now += rng.choice([1 / 30, 1 / 30, 0.05, 0.2])
            if rng.random() < 0.5:
                lum = rng.choice([0.0, 0.05, 0.5, 0.95, 1.0, rng.random()])
            samples.append([lum, now])
        runs.append(samples)
    js = run_js({"guard": runs})["guard"]
    held_somewhere = False
    for samples, result in zip(runs, js):
        guard = animation.FlashGuard(1)
        shown = [guard.filter(0, lum, i, now) for i, (lum, now) in enumerate(samples)]
        assert shown == result["shown"]
        assert guard.holds == result["holds"]
        held_somewhere = held_somewhere or guard.holds > 0
    assert held_somewhere, "the test inputs never made the guard act"

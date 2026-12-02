"""Tests for the kubusd engine: which pattern shows, and thread safety."""

import random
import threading

from kubusd.engine import DEFAULT_STEPS, Engine
from shared import animation, schema


class Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def steps_of(*colors, duration=2):
    return schema.canonical_steps([
        {"duration_s": duration,
         "cubes": {"0": {"primitive": "static",
                         "params": {"colors": [c], "brightness": 1.0}}}}
        for c in colors])


def test_default_show_is_valid_and_runs_at_start():
    schema.canonical_steps(DEFAULT_STEPS)
    clock = Clock()
    engine = Engine(clock)
    clock.now += 0.5
    frame = engine.render()
    assert len(frame) == 3
    assert frame[0] == frame[1] == frame[2] == animation.evaluate(
        "rainbow", 0.5, {"speed": 1.0, "brightness": 0.6})


def test_set_steps_starts_the_pattern_now():
    clock = Clock()
    engine = Engine(clock)
    clock.now += 50
    engine.set_steps(steps_of([255, 0, 0], [0, 255, 0]))
    assert engine.render()[0] == [1.0, 0.0, 0.0]
    clock.now += 2.5
    assert engine.render()[0] == [0.0, 1.0, 0.0]
    assert engine.render(now=clock.now + 2.0)[0] == [1.0, 0.0, 0.0]
    engine.show_default()
    assert engine.render()[1] != [0.0, 0.0, 0.0]


def test_time_before_the_start_renders_the_first_frame():
    clock = Clock()
    engine = Engine(clock)
    engine.set_steps(steps_of([255, 0, 0]))
    assert engine.render(now=clock.now - 5)[0] == [1.0, 0.0, 0.0]


def test_render_error_shows_dark_and_never_raises(monkeypatch):
    engine = Engine(Clock())

    def boom(seq, t):
        raise RuntimeError("boom")

    monkeypatch.setattr(animation, "render", boom)
    assert engine.render() == [[0.0, 0.0, 0.0]] * 3
    assert engine.render_errors == 1
    monkeypatch.undo()
    assert engine.render()[0] != [0.0, 0.0, 0.0]


def test_a_pattern_swapped_in_mid_frame_cannot_break_the_frame(monkeypatch):
    """The render loop used to read the step list three times per frame; a
    shorter pattern arriving in between raised IndexError and killed it."""
    clock = Clock()
    engine = Engine(clock)
    engine.set_steps(steps_of([255, 0, 0], [0, 255, 0], [0, 0, 255],
                              [255, 255, 0], [0, 255, 255]))
    clock.now += 9.0  # in the last of five steps
    real = animation.evaluate

    def swapping_evaluate(name, t, params):
        engine.set_steps(steps_of([255, 255, 255]))  # the MQTT thread strikes
        return real(name, t, params)

    monkeypatch.setattr(animation, "evaluate", swapping_evaluate)
    assert engine.render()[0] == [0.0, 1.0, 1.0]  # the frame it started with
    assert engine.render_errors == 0
    monkeypatch.undo()
    assert engine.render()[0] == [1.0, 1.0, 1.0]


def test_concurrent_swaps_and_renders():
    engine = Engine()
    rng = random.Random(1)
    patterns = [steps_of(*[[rng.randint(0, 255)] * 3 for _ in range(rng.randint(1, 20))],
                         duration=0.5) for _ in range(30)]
    stop = threading.Event()

    def swapper():
        while not stop.is_set():
            engine.set_steps(rng.choice(patterns))

    thread = threading.Thread(target=swapper)
    thread.start()
    try:
        for _ in range(5000):
            frame = engine.render()
            assert len(frame) == 3 and all(len(c) == 3 for c in frame)
    finally:
        stop.set()
        thread.join()
    assert engine.render_errors == 0

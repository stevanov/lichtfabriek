"""Flash measurement for the V14 tests, written independently of the guard.

A flash is a pair of opposing changes in relative luminance of at least 10 %
of full white. `large_changes` lists the moments the light made such a change
in a new direction; no more than six of those in any second means no more
than three flashes in any second.
"""

from shared import animation


def large_changes(samples, threshold=animation.FLASH_THRESHOLD) -> list[float]:
    """`samples` = [(time, luminance), ...] -> times of the large changes."""
    samples = iter(samples)
    _, extreme = next(samples)
    direction = 0
    times = []
    for t, lum in samples:
        delta = lum - extreme
        if direction != 0 and delta * direction >= 0:
            extreme = lum
        elif abs(delta) >= threshold:
            times.append(t)
            direction = 1 if delta > 0 else -1
            extreme = lum
    return times


def worst_window(times: list[float], window: float = 1.0) -> int:
    """The most changes found in any `window` seconds."""
    worst = start = 0
    for end in range(len(times)):
        while times[end] - times[start] >= window:
            start += 1
        worst = max(worst, end - start + 1)
    return worst


def light(color, gamma=animation.DEFAULT_GAMMA) -> float:
    """Luminance of the light a primitive color produces."""
    return animation.luminance(animation.to_linear(color, gamma))

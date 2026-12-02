"""kubusd animation engine.

Holds the pattern that is showing and renders the three cube colors for a
point in time. The animation math itself is in `shared/animation.py`, shared
with the console preview (V23).

The MQTT thread swaps patterns while the render loop reads them: a pattern is
compiled into an immutable sequence first and then installed with a single
assignment, so a frame is always rendered from one consistent pattern.
"""

from __future__ import annotations

import logging
import time

from shared import animation

log = logging.getLogger("kubusd.engine")

# built-in show: first boot, after a revoke, and when nothing else is usable
DEFAULT_STEPS = [{
    "duration_s": 60.0,
    "cubes": {str(c): {"primitive": "rainbow",
                       "params": {"speed": 1.0, "brightness": 0.6}}
              for c in range(animation.NUM_CUBES)},
}]

_OFF = [[0.0, 0.0, 0.0] for _ in range(animation.NUM_CUBES)]


class Engine:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._current = (animation.compile_steps(DEFAULT_STEPS), clock())
        self.render_errors = 0

    def set_steps(self, steps: list[dict], now: float | None = None) -> None:
        """Show `steps` (already validated, canonical) from its beginning."""
        sequence = animation.compile_steps(steps)
        self._current = (sequence, self._clock() if now is None else now)

    def show_default(self, now: float | None = None) -> None:
        self.set_steps(DEFAULT_STEPS, now)

    def render(self, now: float | None = None) -> list[list[float]]:
        """Colors of the three cubes (0..1, before gamma) at time `now`.

        Never raises: a pattern that fails to render shows dark and is
        counted, the render loop carries on."""
        sequence, started = self._current
        t = (self._clock() if now is None else now) - started
        try:
            return animation.render(sequence, t if t > 0.0 else 0.0)
        except Exception as e:  # noqa: BLE001
            self.render_errors += 1
            if self.render_errors <= 5 or self.render_errors % 1000 == 0:
                log.error("render error #%d: %r", self.render_errors, e)
            return [list(c) for c in _OFF]

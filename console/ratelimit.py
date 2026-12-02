"""A small in-memory rate limiter (V7).

One sliding window per key (the client IP). The console is one process, so
memory is the right place: nothing to clean up in the database and nothing a
flood can fill.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, limit: int, window: float = 60.0, clock=time.monotonic):
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        """Count one attempt for `key`. False when it is over the limit."""
        now = self._clock()
        with self._lock:
            if len(self._hits) > 10_000:
                self._prune(now)
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def _prune(self, now: float) -> None:
        for key in [k for k, hits in self._hits.items()
                    if not hits or hits[-1] <= now - self.window]:
            del self._hits[key]

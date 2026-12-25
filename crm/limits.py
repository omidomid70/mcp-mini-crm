"""In-memory rate limiting. Counters reset when the server restarts."""

import ipaddress
import time
from collections import deque
from collections.abc import Callable

MAX_TRACKED_KEYS = 10_000


class RateLimiter:
    """Allow at most `limit` hits per key within a sliding time window."""

    def __init__(
        self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str = "") -> bool:
        now = self._clock()
        if len(self._hits) >= MAX_TRACKED_KEYS:
            # Forget expired keys so that memory stays bounded.
            self._hits = {k: v for k, v in self._hits.items() if now - v[-1] < self._window}
            if len(self._hits) >= MAX_TRACKED_KEYS and key not in self._hits:
                return False
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] >= self._window:
            hits.popleft()
        if len(hits) >= self._limit:
            return False
        hits.append(now)
        return True


def client_key(address: str) -> str:
    """Group IPv6 addresses by /64, because one user usually controls a whole block."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return "unknown"
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)

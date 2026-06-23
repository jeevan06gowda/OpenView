"""In-memory rate limiting (sliding window).

Used to throttle login attempts per client IP to slow down brute-force
attacks. The limiter is deliberately simple and dependency-free; for a
multi-replica deployment you would back this with a shared store (e.g. Redis),
but the interface here stays the same.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, Optional


class RateLimiter:
    """A thread-safe sliding-window rate limiter.

    ``allow(key)`` records a hit and returns ``True`` if the key is still under
    its limit within the window, or ``False`` if the request should be blocked.
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, hits: Deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while hits and hits[0] <= cutoff:
            hits.popleft()

    def allow(self, key: str) -> bool:
        """Record a request for ``key``; return False if over the limit."""
        now = self._clock()
        with self._lock:
            hits = self._hits[key]
            self._prune(hits, now)
            if len(hits) >= self.max_requests:
                return False
            hits.append(now)
            return True

    def remaining(self, key: str) -> int:
        """Return how many requests ``key`` may still make in the window."""
        now = self._clock()
        with self._lock:
            hits = self._hits[key]
            self._prune(hits, now)
            return max(0, self.max_requests - len(hits))

    def reset(self, key: Optional[str] = None) -> None:
        """Clear state for one key, or all keys when ``key`` is ``None``."""
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


# --- Process-wide login limiter, built lazily from the security config -------

_login_limiter: Optional[RateLimiter] = None
_login_params: Optional[tuple] = None


def get_login_limiter() -> Optional[RateLimiter]:
    """Return the shared login limiter, or ``None`` when disabled.

    Rebuilds the limiter if the configured limits change (e.g. after a config
    reload).
    """

    global _login_limiter, _login_params

    # Imported lazily to avoid a circular import at module load.
    from config import get_config

    try:
        config = get_config()
    except Exception:
        return None
    if not config.security or not config.security.rate_limit_enabled:
        return None

    sec = config.security
    params = (sec.login_max_attempts, sec.login_window_seconds)
    if _login_limiter is None or _login_params != params:
        _login_limiter = RateLimiter(
            sec.login_max_attempts, float(sec.login_window_seconds)
        )
        _login_params = params
    return _login_limiter


# --- Process-wide analysis limiter (per user/IP), built lazily ---------------

_analysis_limiter: Optional[RateLimiter] = None
_analysis_params: Optional[tuple] = None


def get_analysis_limiter() -> Optional[RateLimiter]:
    """Return the shared analysis limiter, or ``None`` when disabled.

    This throttles expensive cluster diagnostics ("analysis") requests. It is
    keyed by the caller's identity (username) or IP by the web layer.
    """

    global _analysis_limiter, _analysis_params

    from config import get_config

    try:
        config = get_config()
    except Exception:
        return None
    if not config.security or not config.security.analysis_rate_limit_enabled:
        return None

    sec = config.security
    params = (sec.analysis_max_requests, sec.analysis_window_seconds)
    if _analysis_limiter is None or _analysis_params != params:
        _analysis_limiter = RateLimiter(
            sec.analysis_max_requests, float(sec.analysis_window_seconds)
        )
        _analysis_params = params
    return _analysis_limiter


def reset_rate_limits() -> None:
    """Reset all shared limiters (used by tests and on config reload)."""
    global _login_limiter, _login_params, _analysis_limiter, _analysis_params
    _login_limiter = None
    _login_params = None
    _analysis_limiter = None
    _analysis_params = None

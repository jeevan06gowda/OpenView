"""Rate limiting tests: the limiter primitive and the login endpoint."""

from __future__ import annotations

import pytest

from config import get_config
from security.rate_limit import RateLimiter

from .conftest import USERS


class _FakeClock:
    """A manually-advanced clock for deterministic window tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestRateLimiterPrimitive:
    def test_allows_up_to_limit_then_blocks(self):
        limiter = RateLimiter(max_requests=3, window_seconds=60)
        assert limiter.allow("ip") is True
        assert limiter.allow("ip") is True
        assert limiter.allow("ip") is True
        # Fourth request within the window is blocked.
        assert limiter.allow("ip") is False

    def test_keys_are_independent(self):
        limiter = RateLimiter(max_requests=1, window_seconds=60)
        assert limiter.allow("a") is True
        assert limiter.allow("a") is False
        # A different key has its own budget.
        assert limiter.allow("b") is True

    def test_window_slides_and_frees_budget(self):
        clock = _FakeClock()
        limiter = RateLimiter(max_requests=2, window_seconds=10, clock=clock)
        assert limiter.allow("ip") is True
        assert limiter.allow("ip") is True
        assert limiter.allow("ip") is False
        # Advance past the window; old hits expire and budget is restored.
        clock.advance(11)
        assert limiter.allow("ip") is True

    def test_remaining_counts_down(self):
        limiter = RateLimiter(max_requests=2, window_seconds=60)
        assert limiter.remaining("ip") == 2
        limiter.allow("ip")
        assert limiter.remaining("ip") == 1

    def test_reset_clears_state(self):
        limiter = RateLimiter(max_requests=1, window_seconds=60)
        assert limiter.allow("ip") is True
        assert limiter.allow("ip") is False
        limiter.reset("ip")
        assert limiter.allow("ip") is True

    @pytest.mark.parametrize("bad", [0, -1])
    def test_invalid_limits_rejected(self, bad):
        with pytest.raises(ValueError):
            RateLimiter(max_requests=bad, window_seconds=60)
        with pytest.raises(ValueError):
            RateLimiter(max_requests=1, window_seconds=bad)


class TestLoginRateLimiting:
    def _attempt(self, client, ip):
        return client.post(
            "/login",
            data={"username": "admin", "password": "wrong-password"},
            headers={"X-Forwarded-For": ip},
        )

    def test_repeated_logins_eventually_blocked(self, client):
        max_attempts = get_config().security.login_max_attempts
        ip = "203.0.113.7"  # dedicated key, isolated from other tests

        # The first `max_attempts` get through to authentication (401).
        for _ in range(max_attempts):
            resp = self._attempt(client, ip)
            assert resp.status_code == 401

        # The next one is throttled.
        blocked = self._attempt(client, ip)
        assert blocked.status_code == 429
        assert "Too many login attempts" in blocked.text

    def test_other_ip_not_affected(self, client):
        max_attempts = get_config().security.login_max_attempts
        for _ in range(max_attempts + 1):
            self._attempt(client, "203.0.113.8")

        # A different client IP still has its full budget.
        other = self._attempt(client, "203.0.113.9")
        assert other.status_code == 401

    def test_valid_login_still_works_under_limit(self, client):
        resp = client.post(
            "/login",
            data={"username": "viewer", "password": USERS["viewer"]["password"]},
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        assert resp.status_code == 303

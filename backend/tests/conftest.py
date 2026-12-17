import pytest

from thesys import rate_limit


@pytest.fixture(autouse=True)
def fresh_rate_limiter(monkeypatch):
    """Each test gets its own limiter, and a simulated 429 does not make the suite sleep."""
    rate_limit.reset()
    monkeypatch.setattr(rate_limit.AdaptiveLimiter, "shared_pause", lambda self: 0.)
    original = rate_limit.AdaptiveLimiter.throttled

    def throttled(self, delay=None):
        result = original(self, delay)
        self.pause_until = 0.
        return result

    monkeypatch.setattr(rate_limit.AdaptiveLimiter, "throttled", throttled)
    yield
    rate_limit.reset()

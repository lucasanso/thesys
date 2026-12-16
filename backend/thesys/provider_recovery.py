"""Circuit breaker state shared by the API and workers on the same installation."""
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from .db import db
from .execution import env_int

PROBE_INTERVAL = 30
PROBE_LIMIT = 600


def retry_after(headers, fallback):
    value = headers.get("retry-after") if headers else None
    if not value:
        return fallback
    try:
        return max(0., float(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            return max(0., (date - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return fallback


def failure(fingerprint, detail, permanent=False, *, delay=0):
    now = time.time()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM provider_breakers WHERE fingerprint=?", (fingerprint,)).fetchone()
        reset = not row or row["first_failure"] < now - 60 and row["opened"] is None
        first = now if reset else row["first_failure"]
        count = 1 if reset else row["failures"] + 1
        opened = row["opened"] if row else None
        if opened is None and (permanent or count >= env_int("LLM_BREAKER_FAILURES", 3)):
            opened = now
        probe = max(now + max(PROBE_INTERVAL, delay), row["probe_at"] or 0 if row else 0) if opened is not None else None
        conn.execute("INSERT OR REPLACE INTO provider_breakers VALUES (?,?,?,?,?,?,?)",
                     (fingerprint, count, first, opened, probe, detail, int(permanent)))
    return opened is not None


def clear(fingerprint, *, only_closed=False):
    with db() as conn:
        conn.execute("DELETE FROM provider_breakers WHERE fingerprint=? AND (NOT ? OR opened IS NULL)", (fingerprint, only_closed))


def blocked(fingerprint):
    with db() as conn:
        return conn.execute("SELECT * FROM provider_breakers WHERE fingerprint=? AND opened IS NOT NULL", (fingerprint,)).fetchone()

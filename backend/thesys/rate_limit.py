"""Adaptive request pacing for the LLM provider (AIMD plus an optional requests-per-minute bucket).

The provider answers bursts with HTTP 429. A fixed semaphore either wastes capacity or keeps hitting the
limit, so concurrency starts at LLM_CONCURRENCY, halves on every 429 and grows by one after
LLM_AIMD_RECOVER successes in a row, up to LLM_CONCURRENCY_MAX. A 429 also pauses every caller for the
Retry-After delay. The pause is written to the shared SQLite database, so the API (chat) and the worker
(audits) back off together instead of adding their limits up.
"""
import os
import random
import threading
import time
from collections import deque

from .execution import env_int
from .db import db


def env_float(name, default):
    try:
        return max(0., float(os.environ.get(name, default)))
    except ValueError:
        return default


class AdaptiveLimiter:
    def __init__(self, start=None, ceiling=None, recover=None, rpm=None):
        self.ceiling = ceiling or env_int("LLM_CONCURRENCY_MAX", env_int("LLM_CONCURRENCY", 4), low=1, high=64)
        self.limit = float(min(self.ceiling, start or env_int("LLM_CONCURRENCY", 4, low=1, high=64)))
        self.recover = recover or env_int("LLM_AIMD_RECOVER", 20, low=1, high=1000)
        self.rpm = env_float("LLM_RPM", 0) if rpm is None else rpm
        self.active = 0
        self.streak = 0
        self.pause_until = 0.
        self.checked = 0.
        self.started = deque()
        self.condition = threading.Condition()

    def shared_pause(self):
        now = time.time()
        if now - self.checked < 1:
            return self.pause_until
        self.checked = now
        try:
            with db() as conn:
                row = conn.execute("SELECT pause_until FROM llm_throttle WHERE singleton=1").fetchone()
            if row and row[0] > self.pause_until:
                self.pause_until = row[0]
        except Exception:
            pass
        return self.pause_until

    def wait_time(self):
        now = time.time()
        delay = self.shared_pause() - now
        if self.rpm:
            while self.started and now - self.started[0] >= 60:
                self.started.popleft()
            if len(self.started) >= self.rpm:
                delay = max(delay, 60 - (now - self.started[0]))
        return delay

    def acquire(self):
        with self.condition:
            while True:
                if self.active < max(1, int(self.limit)):
                    delay = self.wait_time()
                    if delay <= 0:
                        self.active += 1
                        self.started.append(time.time())
                        return
                    self.condition.wait(min(delay, 5))
                else:
                    self.condition.wait(5)

    def release(self):
        with self.condition:
            self.active -= 1
            self.condition.notify_all()

    def success(self):
        with self.condition:
            self.streak += 1
            if self.streak >= self.recover and self.limit < self.ceiling:
                self.limit += 1
                self.streak = 0
                self.condition.notify_all()

    def throttled(self, delay=None):
        delay = min(120., delay if delay and delay > 0 else 5 + random.random() * 10)
        with self.condition:
            self.limit = max(1., self.limit / 2)
            self.streak = 0
            self.pause_until = max(self.pause_until, time.time() + delay)
            until = self.pause_until
        try:
            with db() as conn:
                conn.execute("""INSERT INTO llm_throttle(singleton,pause_until) VALUES(1,?)
                                ON CONFLICT(singleton) DO UPDATE SET pause_until=max(pause_until,excluded.pause_until)""",
                             (until,))
        except Exception:
            pass
        return delay

    def state(self):
        return {"concurrency": int(self.limit), "active": self.active, "ceiling": self.ceiling}

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


_limiter = None
_lock = threading.Lock()


def limiter():
    global _limiter
    with _lock:
        if _limiter is None:
            _limiter = AdaptiveLimiter()
        return _limiter


def reset():
    global _limiter
    with _lock:
        _limiter = None

"""Timing shared by worker stages, retrieval, and provider calls."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import perf_counter

ACTIVE = ContextVar("audit_timings", default=None)


def record(stage, seconds, count=1):
    timings = ACTIVE.get()
    if timings is not None:
        value = timings.setdefault(stage, {"s": 0., "n": 0})
        value["s"] += seconds
        value["n"] += count


@contextmanager
def measure(stage, count=1):
    start = perf_counter()
    try:
        yield
    finally:
        record(stage, perf_counter() - start, count)


@contextmanager
def collect():
    timings = {}
    token = ACTIVE.set(timings)
    try:
        yield timings
    finally:
        ACTIVE.reset(token)


def timed(stage):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with measure(stage):
                return function(*args, **kwargs)
        return wrapped
    return decorate

"""Expensive objects are created once, even when several requests ask for them at the same moment."""
import threading
from functools import wraps

# Importing and starting model libraries from two threads at once fails, so every first load waits its turn.
_LOADING = threading.RLock()


def load_once(function):
    ready = {}

    @wraps(function)
    def call():
        # After the first load no request waits for the lock.
        if "value" in ready:
            return ready["value"]
        with _LOADING:
            if "value" not in ready:
                ready["value"] = function()
            return ready["value"]

    def clear():
        with _LOADING:
            ready.clear()

    call.cache_clear = clear
    return call

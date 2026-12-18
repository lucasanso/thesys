import threading
import time

from thesys.rate_limit import AdaptiveLimiter


def limiter(**kwargs):
    item = AdaptiveLimiter(**{"start": 4, "ceiling": 8, "recover": 2, "rpm": 0, **kwargs})
    item.shared_pause = lambda: item.pause_until
    return item


def test_429_halves_concurrency_and_pauses_callers():
    item = limiter()
    item.throttled(0.3)
    item.pause_until = time.time() + 0.3
    assert item.state()["concurrency"] == 2
    started = time.monotonic()
    with item:
        pass
    assert time.monotonic() - started >= 0.25


def test_successes_grow_concurrency_up_to_the_ceiling():
    item = limiter(start=7)
    for _ in range(10):
        item.success()
    assert item.state()["concurrency"] == 8


def test_never_exceeds_current_concurrency():
    item, peak, lock = limiter(start=3, ceiling=3), [0], threading.Lock()

    def work():
        with item:
            with lock:
                peak[0] = max(peak[0], item.active)
            time.sleep(0.05)

    threads = [threading.Thread(target=work) for _ in range(12)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert peak[0] == 3


def test_requests_per_minute_bucket_blocks_when_full():
    item = limiter(rpm=2)
    for _ in range(2):
        with item:
            pass
    assert item.wait_time() > 50

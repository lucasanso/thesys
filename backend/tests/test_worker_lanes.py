"""The analysis and the ingestion lanes: separate processes, or one process that shares the models."""
import threading

import pytest

from thesys import retrieval, worker


class Stop(BaseException):
    pass


@pytest.fixture
def lanes(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "DATA", tmp_path)
    monkeypatch.setattr(worker, "setup_logging", lambda: None)
    monkeypatch.setattr(worker, "recover", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "chat_loop", lambda stop: None)

    def stop(lane):
        raise Stop
    monkeypatch.setattr(worker, "process_once", stop)


def test_the_other_lane_waits_until_the_models_are_loaded(lanes, monkeypatch):
    order, warm = [], threading.Event()

    def prewarm():
        thread = threading.Thread(target=lambda: (threading.Event().wait(.2), order.append(("loaded", warm.is_set()))))
        thread.start()
        return thread
    monkeypatch.setattr(retrieval, "prewarm", prewarm)
    with pytest.raises(Stop):
        worker.work_loop("audit", "a.lock", warm)
    assert order == [("loaded", False)] and warm.is_set()


def test_the_companion_lane_starts_inside_the_analysis_process(lanes, monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(retrieval, "prewarm", lambda: None)
    monkeypatch.setattr(worker, "companion_lane", started.set)
    with pytest.raises(Stop):
        worker.work_loop("audit", "a.lock", None, True)
    assert started.wait(2)


def test_the_process_ends_when_the_companion_lane_stops(monkeypatch):
    codes = []

    def fail(*args):
        raise RuntimeError("x")
    monkeypatch.setattr(worker, "work_loop", fail)
    monkeypatch.setattr(worker.os, "_exit", codes.append)
    worker.companion_lane()
    assert codes == [1]

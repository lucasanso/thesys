"""Serialize local model execution and batch concurrent claims."""
import os
from concurrent.futures import Future
from functools import lru_cache
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from .execution import env_int


class Batches:
    def __init__(self, compute):
        self.compute = compute
        self.queue = Queue()
        Thread(target=self.run, daemon=True).start()

    def __call__(self, items):
        if not items:
            return []
        response = Future()
        self.queue.put((items, response))
        return response.result()

    def run(self):
        while True:
            items, response = self.queue.get()
            requests = [(len(items), response)]
            all_items = list(items)
            limit = env_int("ONNX_BATCH_PAIRS", 64, high=512)
            deadline = monotonic() + .008
            while len(all_items) < limit:
                try:
                    extra, response = self.queue.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    break
                all_items.extend(extra)
                requests.append((len(extra), response))
            try:
                results = list(self.compute(all_items))
                if len(results) != len(all_items):
                    raise ValueError("O modelo local retornou um lote incompleto.")
            except Exception as failure:
                for _, response in requests:
                    response.set_exception(failure)
            else:
                offset = 0
                for size, response in requests:
                    response.set_result(results[offset:offset + size])
                    offset += size


@lru_cache
def onnx_providers():
    import onnxruntime as ort

    configured = os.environ.get("ONNX_PROVIDER", "auto").strip() or "auto"
    hardware = ("MIGraphXExecutionProvider", "ROCMExecutionProvider", "CUDAExecutionProvider")
    available = ort.get_available_providers()
    if configured != "auto" and configured not in available:
        import logging
        logging.getLogger(__name__).warning("ONNX provider unavailable: %s", configured)
    selected = next((provider for provider in hardware if provider in available), None) if configured == "auto" else configured
    return [selected, "CPUExecutionProvider"] if selected in hardware and selected in available else ["CPUExecutionProvider"]

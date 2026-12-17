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


class FixedShapeSession:
    """MIGraphX compiles the model again for every new input shape, which takes minutes per shape.
    Pad each call to a few fixed shapes (batch and sequence buckets) so that only those get compiled,
    then cut the outputs back. Padded tokens carry attention_mask 0, so real tokens are unaffected.
    Inputs longer than the largest bucket are truncated to it: on a Radeon under WSL a 1536-token batch
    runs about 80 times slower than a 1024-token one, so the tail of the longest passages is dropped."""

    def __init__(self, session, batch=8, lengths=(128, 256, 512)):
        self.session, self.batch, self.lengths = session, batch, lengths

    def __getattr__(self, name):
        return getattr(self.session, name)

    def bucket(self, length):
        return next(size for size in self.lengths if length <= size)

    def run(self, output_names, feed, *args, **kwargs):
        import numpy as np

        arrays = {name: np.asarray(value) for name, value in feed.items()}
        rows = next(iter(arrays.values())).shape[0]
        if rows > self.batch:
            parts = [self.run(output_names, {k: v[i:i + self.batch] for k, v in arrays.items()}, *args, **kwargs)
                     for i in range(0, rows, self.batch)]
            return [np.concatenate(pieces, axis=0) for pieces in zip(*parts)]
        length = max(value.shape[1] for value in arrays.values() if value.ndim == 2)
        if length > self.lengths[-1]:
            length = self.lengths[-1]
            arrays = {name: value[:, :length] if value.ndim == 2 else value for name, value in arrays.items()}
        target = self.bucket(length)
        padded = {}
        for name, value in arrays.items():
            if value.ndim == 2:
                fill = np.zeros((self.batch, target), dtype=value.dtype)
                fill[:rows, :value.shape[1]] = value
                if name == "attention_mask":
                    fill[rows:, 0] = 1  # keep padding rows well defined
                padded[name] = fill
            else:
                padded[name] = value
        outputs = self.session.run(output_names, padded, *args, **kwargs)
        trimmed = []
        for output in outputs:
            output = output[:rows]
            if output.ndim >= 2 and output.shape[1] == target:
                output = output[:, :length]
            trimmed.append(output)
        return trimmed


def migraphx_lengths():
    lengths = tuple(sorted(int(v) for v in os.environ.get("MIGRAPHX_LENGTHS", "1024").split(",") if v.strip()))
    return lengths or (1024,)


def token_budget():
    """Largest input the GPU model accepts, or None when the model runs on the CPU without a limit."""
    return migraphx_lengths()[-1] if onnx_providers()[0] == "MIGraphXExecutionProvider" else None


def fixed_shapes(model):
    """Wrap the ONNX session inside a fastembed model when the MIGraphX provider runs it."""
    if onnx_providers()[0] != "MIGraphXExecutionProvider":
        return model
    inner = getattr(model, "model", None)
    session = getattr(inner, "model", None)
    if session is not None and hasattr(session, "run") and not isinstance(session, FixedShapeSession):
        inner.model = FixedShapeSession(session, batch=env_int("MIGRAPHX_BATCH", 8, low=1, high=64), lengths=migraphx_lengths())
    return model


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

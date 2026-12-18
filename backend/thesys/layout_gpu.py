"""Runs the PyMuPDF layout models (blocks, image features, table grid) on the AMD GPU through MIGraphX.

PyMuPDF only knows CUDA, so its session factory is replaced before the layout package loads. MIGraphX compiles
once per input shape and keeps the compiled programs in ORT_MIGRAPHX_MODEL_CACHE_PATH, so repeated page shapes are
free; any failure falls back to the CPU session PyMuPDF would have made.
"""
import importlib
import os
import pkgutil


def enable():
    if os.environ.get("PDF_LAYOUT_PROVIDER", "cpu").lower() != "migraphx":
        return False
    import onnxruntime as ort
    if "MIGraphXExecutionProvider" not in ort.get_available_providers():
        return False
    from pymupdf.layout import onnx as package
    from pymupdf.layout.onnx import common_util
    cpu_session = common_util.make_session

    def make_session(model_path, providers=None):
        try:
            options = ort.SessionOptions()
            options.enable_cpu_mem_arena = False
            return ort.InferenceSession(model_path, sess_options=options, providers=[
                ("MIGraphXExecutionProvider", {"migraphx_fp16_enable": os.environ.get("PDF_LAYOUT_FP16", "0")}),
                "CPUExecutionProvider"])
        except Exception:
            return cpu_session(model_path, providers)

    common_util.make_session = make_session
    for module in pkgutil.iter_modules(package.__path__):
        loaded = importlib.import_module(f"{package.__name__}.{module.name}")
        if getattr(loaded, "make_session", None) is cpu_session:
            loaded.make_session = make_session
    return True

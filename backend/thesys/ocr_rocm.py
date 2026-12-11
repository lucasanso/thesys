"""Private image-to-text service for EasyOCR on an AMD RDNA 4 GPU."""
import io
import logging
import os
from contextlib import asynccontextmanager
from threading import Lock

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .ocr_contract import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, MAX_OCR_TEXT

LOG = logging.getLogger(__name__)
DEVICE = "cuda:0"  # PyTorch exposes HIP devices through torch.cuda.


def load_model():
    import torch

    if not torch.version.hip or not torch.cuda.is_available():
        raise RuntimeError("PyTorch com ROCm e uma GPU AMD acessível são necessários.")
    properties = torch.cuda.get_device_properties(0)
    architecture = getattr(properties, "gcnArchName", "").split(":", 1)[0]
    if architecture not in {"gfx1200", "gfx1201"}:
        raise RuntimeError(f"Selecione uma GPU RDNA 4 (gfx1200/gfx1201). Detectada: {architecture or 'desconhecida'}.")
    # Exercise a GPU kernel before advertising readiness.
    if (torch.ones((16, 16), device=DEVICE) @ torch.ones((16, 16), device=DEVICE))[0, 0].item() != 16:
        raise RuntimeError("Falha no teste de execução ROCm.")

    import easyocr

    reader = easyocr.Reader(["pt", "en"], gpu=DEVICE, verbose=False, download_enabled=False,
                            model_storage_directory=os.environ.get("THESYS_OCR_MODELS", "/opt/ocr-models"))
    return reader, architecture


def read_png(payload):
    import numpy as np
    from PIL import Image

    try:
        with Image.open(io.BytesIO(payload), formats=["PNG"]) as png:
            if png.width * png.height > MAX_IMAGE_PIXELS:
                raise ValueError("Imagem acima do limite de pixels.")
            return np.asarray(png.convert("L"))
    except Image.DecompressionBombError as failure:
        raise ValueError("Imagem acima do limite de pixels.") from failure


def recognize(reader, image):
    import torch

    with torch.inference_mode():
        lines = reader.readtext(image, detail=1, paragraph=False, workers=0, batch_size=1)
    texts = []
    scores = []
    for _, value, confidence in lines:
        text = value.strip()
        if text:
            texts.append(text)
            scores.append(float(confidence))
    result = "\n".join(texts)
    if len(result) > MAX_OCR_TEXT or any(not 0 <= score <= 1 for score in scores):
        raise ValueError("Resultado de OCR inválido.")
    characters = sum(len(text) for text in texts)
    confidence = sum(len(text) * value for text, value in zip(texts, scores)) / characters if characters else 0.0
    return {"text": result, "confidence": confidence}


@asynccontextmanager
async def lifespan(app):
    app.state.reader, app.state.architecture = load_model()
    app.state.device_lock = Lock()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health(request: Request):
    return {"status": "ok", "backend": "rocm", "architecture": request.app.state.architecture}


@app.post("/recognize")
async def read_page(request: Request):
    if request.headers.get("content-type") != "image/png":
        raise HTTPException(415, "Envie uma imagem PNG.")
    payload = bytearray()
    async for part in request.stream():
        if len(payload) + len(part) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Imagem acima do limite para OCR.")
        payload.extend(part)

    def infer():
        try:
            image = read_png(payload)
        except (OSError, ValueError, SyntaxError) as failure:
            raise HTTPException(422, "Imagem de OCR inválida.") from failure
        try:
            with request.app.state.device_lock:
                return recognize(request.app.state.reader, image)
        except Exception as failure:
            LOG.error("Falha no OCR ROCm: %s", type(failure).__name__)
            raise HTTPException(503, "Falha ao reconhecer o texto na GPU.") from failure

    return await run_in_threadpool(infer)

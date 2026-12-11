"""Entry point for the resource-limited PDF extraction process."""
import json
import os
import re
import resource
import sys
from urllib.parse import urlsplit

import pymupdf

from .ocr_contract import MAX_IMAGE_BYTES, MAX_OCR_TEXT, MIN_OCR_CONFIDENCE, ROCM_OCR_FAILED

DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def garbled(text):
    """Detect text layers with broken font encodings, which extract as replacement or private-use characters."""
    visible = [char for char in text if not char.isspace()]
    if len(visible) < 200:
        return False
    broken = sum(char == "\ufffd" or "\ue000" <= char <= "\uf8ff" or ord(char) < 32 for char in visible)
    letters = sum(char.isalpha() for char in visible)
    return broken / len(visible) > .05 or letters / len(visible) < .45


class RocmOcrError(Exception):
    pass


def read_rocm(page, address):
    import httpx

    zoom = min(180 / 72, 2499 / max(page.rect.width, page.rect.height))
    image = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB, alpha=False).tobytes("png")
    if len(image) > MAX_IMAGE_BYTES:
        raise RocmOcrError("Página acima do limite de imagem.")

    try:
        payload = bytearray()
        with httpx.stream("POST", address + "/recognize", content=image, headers={"Content-Type": "image/png"},
                          timeout=90, trust_env=False) as result:
            result.raise_for_status()
            for chunk in result.iter_bytes():
                payload.extend(chunk)
                if len(payload) > 1_048_576:
                    raise ValueError("Resposta de OCR muito longa.")
        response = json.loads(payload)
        text, confidence = response["text"], response["confidence"]
        if (not isinstance(text, str) or len(text) > MAX_OCR_TEXT or type(confidence) not in {int, float}
                or not 0 <= confidence <= 1):
            raise ValueError("Resultado de OCR inválido.")
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as failure:
        raise RocmOcrError("O serviço de OCR AMD não respondeu corretamente.") from failure
    return text.strip(), confidence


def extract(path):
    rocm_url = os.environ.get("OCR_ROCM_URL", "").strip().rstrip("/")
    if rocm_url:
        address = urlsplit(rocm_url)
        if (address.scheme != "http" or address.hostname not in {"ocr-rocm", "127.0.0.1", "::1", "localhost"}
                or address.username is not None or address.path or address.query or address.fragment):
            raise RocmOcrError("Informe o endereço privado do serviço ROCm.")
    cpu_ocr = os.environ.get("OCR_ENABLED") == "1"
    with pymupdf.open(path) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or not 0 < len(pdf) <= 1500:
            raise ValueError("PDF protegido, inválido ou acima de 1500 páginas.")
        pages = []
        ocr_pages = []
        total_chars = 0
        for index, page in enumerate(pdf, 1):
            blocks = page.get_text("blocks", sort=True)
            text = "\n\n".join(block[4].strip() for block in blocks if block[6] == 0)
            original_chars = len("".join(text.split()))
            broken_layer = garbled(text)
            review = original_chars < 40 or broken_layer
            if review and rocm_url:
                recognized, confidence = read_rocm(page, rocm_url)
                recognized_chars = len("".join(recognized.split()))
                if recognized_chars and (broken_layer or recognized_chars > original_chars) and not garbled(recognized):
                    text = recognized
                    ocr_pages.append(index)
                    review = recognized_chars < 40 or confidence < MIN_OCR_CONFIDENCE
            elif review and cpu_ocr:
                try:
                    recognized = page.get_text(textpage=page.get_textpage_ocr(language="por+eng", dpi=220, full=True))
                except RuntimeError:
                    recognized = ""
                if len("".join(recognized.split())) >= 40 and not garbled(recognized):
                    text, review = recognized, False
                    ocr_pages.append(index)
            total_chars += len(text)
            if len(text) > MAX_OCR_TEXT or total_chars > 12_000_000:
                raise ValueError("PDF excede o limite de texto extraído.")
            label = page.get_label()
            pages.append({"number": index, "text": text, "review": review, "printed": label or None})

        raw = pdf.metadata or {}
        first = pages[0]["text"]
        top = first[:2200]
        doi = DOI.search(top)
        year = YEAR.search(top)
        title = (raw.get("title") or "").strip() or next(
            (line.strip() for line in first.splitlines() if len(line.strip()) > 12), ""
        )
        metadata = {"title": title[:350], "authors": (raw.get("author") or "")[:350],
                    "doi": doi[0].rstrip(".,;)") if doi else None, "year": int(year[0]) if year else None,
                    "pages": len(pages), "review_pages": [p["number"] for p in pages if p["review"]],
                    "ocr_pages": ocr_pages}
        if ocr_pages:
            metadata["ocr_engine"] = "rocm" if rocm_url else "tesseract"
        return {"metadata": metadata, "pages": pages}


if __name__ == "__main__":
    memory = 1_600_000_000
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 125))
    try:
        print(json.dumps(extract(sys.argv[1]), ensure_ascii=False))
    except RocmOcrError:
        raise SystemExit(ROCM_OCR_FAILED) from None

import json
import sys
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from thesys import api, db, llm, ocr_rocm, retrieval, worker

NATIVE = "A versão de referência usa texto pesquisável e mantém a extração direta."
SCANNED = "O protocolo Acácia registrou vinte e cinco amostras independentes."
UNCERTAIN = "O protocolo antigo ficou ilegível na digitalização da folha."


@pytest.fixture
def ocr_endpoint(monkeypatch):
    responses = []
    requests = []

    class OcrHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            image = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, self.headers["Content-Type"], image[:8]))
            status, message = responses.pop(0) if responses else (503, {})
            body = json.dumps(message).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), OcrHandler) as server:
        task = Thread(target=server.serve_forever, daemon=True)
        task.start()
        monkeypatch.setenv("OCR_ROCM_URL", f"http://127.0.0.1:{server.server_port}")
        try:
            yield responses, requests
        finally:
            server.shutdown()
            task.join()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    for key in ("QDRANT_URL", "GROBID_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OCR_ENABLED", "1")
    monkeypatch.setenv("THESYS_USERS", '{"tester":"ocr-fixture-token-with-no-secrets"}')
    monkeypatch.setenv("LLM_MODEL", "fixture-model")

    def unexpected_llm(**_):
        pytest.fail("A extração do PDF chamou a API do LLM")

    monkeypatch.setattr(llm, "OpenAI", unexpected_llm)
    with TestClient(api.app, headers={"Authorization": "Bearer ocr-fixture-token-with-no-secrets"}) as client:
        project_id = client.post("/projects", json={"name": "OCR de teste"}).raise_for_status().json()["id"]
        client.patch(f"/projects/{project_id}", json={"consent": True}).raise_for_status()
        yield client, project_id


def make_pdf(*scans, native=False):
    with pymupdf.open() as document:
        if native:
            document.new_page().insert_text((48, 75), NATIVE)
        for content in scans:
            with pymupdf.open() as source:
                page = source.new_page()
                page.insert_text((48, 75), content)
                pixels = page.get_pixmap()
            page = document.new_page()
            page.insert_image(page.rect, pixmap=pixels)
        return document.tobytes()


def upload(client, project_id, pdf):
    documents = f"/projects/{project_id}/documents"
    document, = client.post(documents, files={"files": ("pdf-teste.pdf", pdf, "application/pdf")}).raise_for_status().json()["documents"]
    assert worker.process_once()
    return next(item for item in client.get(documents).json() if item["id"] == document["id"])


def test_mixed_pdf_uses_private_ocr_only_for_scans_and_indexes_it(project, ocr_endpoint):
    client, project_id = project
    responses, requests = ocr_endpoint
    responses.extend([(200, {"text": SCANNED, "confidence": 0.94}), (200, {"text": UNCERTAIN, "confidence": 0.25})])
    document = upload(client, project_id, make_pdf(SCANNED, UNCERTAIN, native=True))
    document_id = document["id"]
    assert requests == [("/recognize", "image/png", b"\x89PNG\r\n\x1a\n")] * 2
    assert document["status"] == "ready"
    assert document["metadata"]["ocr_pages"] == [2, 3]
    assert document["metadata"]["ocr_engine"] == "rocm"
    assert document["metadata"]["review_pages"] == [3]
    with db.db() as connection:
        pages = connection.execute("SELECT text,review FROM pages WHERE document=? ORDER BY number", (document_id,))
        assert [tuple(row) for row in pages] == [(NATIVE, 0), (SCANNED, 0), (UNCERTAIN, 1)]
        assert connection.execute("SELECT count(*) FROM usage WHERE project=?", (project_id,)).fetchone()[0] == 0
    evidence = retrieval.retrieve(project_id, "Quantas amostras independentes no protocolo Acácia?", [document_id])
    assert any(row["page"] == 2 and SCANNED in row["text"] and not row["review"] for row in evidence)


def test_rocm_replaces_a_long_broken_text_layer_with_shorter_readable_text(project, ocr_endpoint):
    client, project_id = project
    responses, requests = ocr_endpoint
    responses.append((200, {"text": SCANNED, "confidence": 0.94}))
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((48, 75), "1234567890\n" * 25)
        document = upload(client, project_id, pdf.tobytes())

    assert len(requests) == 1
    assert document["status"] == "ready"
    assert document["metadata"]["ocr_pages"] == [1] and not document["metadata"]["review_pages"]
    page = client.get(f'/documents/{document["id"]}/pages/1').raise_for_status().json()
    assert page["text"] == SCANNED


def test_rocm_failure_is_visible_and_retryable_without_cpu_fallback(project, ocr_endpoint):
    client, project_id = project
    responses, requests = ocr_endpoint
    document = upload(client, project_id, make_pdf(SCANNED))
    assert document["status"] == "failed" and "OCR AMD indisponível" in document["error"]
    with db.db() as connection:
        assert connection.execute("SELECT count(*) FROM pages WHERE document=?", (document["id"],)).fetchone()[0] == 0
    responses.append((200, {"text": SCANNED, "confidence": 0.91}))
    client.post(f'/documents/{document["id"]}/reprocess').raise_for_status()
    assert worker.process_once()
    retried, = client.get(f"/projects/{project_id}/documents").json()
    assert retried["status"] == "ready" and len(requests) == 2


def test_rocm_requires_rdna4_and_loads_the_recognizer_on_hip(monkeypatch):
    torch = SimpleNamespace(version=SimpleNamespace(hip=None), cuda=SimpleNamespace(is_available=lambda: True))
    monkeypatch.setitem(sys.modules, "torch", torch)
    with pytest.raises(RuntimeError, match="PyTorch com ROCm"):
        ocr_rocm.load_model()
    torch.version.hip = "7.2.4"
    properties = SimpleNamespace(gcnArchName="gfx1100")
    torch.cuda.get_device_properties = lambda _: properties
    with pytest.raises(RuntimeError, match="RDNA 4"):
        ocr_rocm.load_model()

    class Matrix:
        def __matmul__(self, other):
            return {(0, 0): SimpleNamespace(item=lambda: 16)}

    def ones(shape, *, device):
        assert shape == (16, 16) and device == "cuda:0"
        return Matrix()

    def reader(languages, **settings):
        assert languages == ["pt", "en"] and settings["gpu"] == "cuda:0" and not settings["download_enabled"]
        return SimpleNamespace(readtext=lambda image, **options: [(None, SCANNED, 0.94)])

    properties.gcnArchName = "gfx1201:sramecc-:xnack-"
    torch.ones = ones
    torch.inference_mode = nullcontext
    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=reader))
    monkeypatch.setattr(ocr_rocm, "read_png", lambda payload: object())
    monkeypatch.setattr(ocr_rocm, "MAX_IMAGE_BYTES", 16)
    with TestClient(ocr_rocm.app) as client:
        assert client.get("/health").json() == {"status": "ok", "backend": "rocm", "architecture": "gfx1201"}
        assert client.post("/recognize", content=b"pdf").status_code == 415
        png_header = {"Content-Type": "image/png"}
        assert client.post("/recognize", content=b"x" * 17, headers=png_header).status_code == 413
        assert client.post("/recognize", content=b"image", headers=png_header).json() == {"text": SCANNED, "confidence": 0.94}

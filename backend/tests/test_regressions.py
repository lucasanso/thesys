import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from openai import APIStatusError, APITimeoutError
from starlette.concurrency import run_in_threadpool

from thesys import api, db, retrieval, worker
from thesys.api import app
from thesys.audit import indeterminate, references, split_thesis
from thesys.llm import Paused

TOKEN = "token-exclusivo-para-testes-01234"
AUTH = {"Authorization": "Bearer " + TOKEN}


def test_chapter_range_uses_start_on_previous_page_and_ends_before_next_chapter():
    pages = [
        {"number": 1, "text": "Capítulo 1 — Métodos\n\nPrimeiro parágrafo", "review": 0},
        {"number": 2, "text": "1.1 Amostra\n\nContinuação do método", "review": 0},
        {"number": 3, "text": "2. Resultados\n\nTexto de outro capítulo", "review": 0},
        {"number": 4, "text": "Referências\n[1] Primeira.\n[2] Segunda.\n[3] Terceira.", "review": 0},
    ]
    parts, bibliography = split_thesis(pages, {"chapter": "Métodos", "first": 2, "last": 3})
    assert [part["text"] for part in parts] == ["1.1 Amostra", "Continuação do método"]
    assert [entry.strip() for entry in references("[1–3]", bibliography)] == ["Primeira.", "Segunda.", "Terceira."]
    assert references("[1–10000]", bibliography) == []


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", '{"teste":"' + TOKEN + '"}')
    monkeypatch.delenv("QDRANT_URL", raising=False)
    with TestClient(app, headers=AUTH) as client:
        key = client.post("/projects", json={"name": "Teste"}).json()["id"]
        yield client, f"/projects/{key}"


def test_upload_limits_validation_and_private_http_responses(project):
    client, path = project
    assert client.post("/projects", json={"name": "  "}).status_code == 422
    wrong = client.post(path + "/documents", headers={"Authorization": "Bearer wrong"},
                        files={"files": ("artigo.pdf", b"", "application/pdf")})
    assert wrong.status_code == 401 and wrong.headers["Cache-Control"] == "no-store"
    files = [("files", (f"text-{i}.pdf", b"", "application/pdf")) for i in range(201)]
    excess = client.post(path + "/documents", files=files)
    assert excess.status_code == 400 and "200" in excess.json()["detail"]
    assert client.post(path + "/upload-batches", json={"files": 201}).status_code == 422
    assert client.get(path + "/documents").json() == []


def test_rag_keeps_the_relevant_part_of_a_long_passage_and_its_source_offsets(project, monkeypatch):
    _, path = project
    project_id = path.rsplit("/", 1)[1]
    evidence = "O protocolo Zéfiro mediu acurácia de 17,5% na amostra de referência."
    text = "Uma seção descritiva da equipe apresenta seus comentários. " * 55 + evidence + "\n" + "Anotações gerais. " * 30
    distractor = "Como essa pesquisa foi feita? Para quem e quais são as condições do estudo?"
    with db.db() as conn:
        for name, payload, review in (("source", text, 0), ("distractor", distractor, 0), ("review", evidence, 1)):
            conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status)
                            VALUES (?,?,'article','pdf',?,?,'ready')""", (name, project_id, name, name))
            conn.execute("INSERT INTO pages(document,number,text,review) VALUES (?,1,?,?)", (name, payload, review))
            conn.execute("""INSERT INTO chunks(id,document,page,section,start,end,text)
                            VALUES (?, ?, 1, 'Resultados', 0, ?, ?)""", (name, name, len(payload), payload))
            conn.execute("INSERT INTO lexical(id,project,text) VALUES (?,?,?)", (name, project_id, payload))
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    result, = retrieval.retrieve(project_id, "Como o Zéfiro mediu acurácia para essa amostra?",
                                 ["source", "distractor", "review"], passage_size=340)
    assert result["document"] == "source" and result["start"] > 2000
    assert evidence in result["text"] and len(result["text"]) <= 340
    assert text[result["start"]:result["end"]] == result["text"]


def test_delete_project_requires_owner_to_repeat_the_access_token(project, monkeypatch):
    client, path = project
    other = "token-outro-usuario-teste-012345"
    monkeypatch.setenv("THESYS_USERS", db.dump({"teste": TOKEN, "outro": other}))
    created = client.post(path + "/analysis/text", json={"name": "Rascunho", "text": "Conteúdo para exclusão."})
    document = created.json()["id"]
    original = db.original(path.rsplit("/", 1)[-1], document, "txt")
    assert original.exists()
    assert client.delete(path).status_code == 403
    denied = client.delete(path, headers={api.CONFIRM_TOKEN_HEADER: other})
    assert denied.status_code == 403 and other not in denied.text
    assert client.delete(path, headers={"Authorization": "Bearer " + other, api.CONFIRM_TOKEN_HEADER: other}).status_code == 404
    assert original.exists() and len(client.get(path + "/documents").json()) == 1
    assert client.delete(path, headers={api.CONFIRM_TOKEN_HEADER: TOKEN}).status_code == 204
    assert not original.exists() and client.get(path + "/documents").status_code == 404


def test_pdf_batch_waits_for_every_file(project):
    client, path = project
    endpoint = path + "/documents"
    files = [("files", (f"{i}.pdf", f"%PDF-1.7\n% {i}".encode(), "application/pdf")) for i in range(200)]
    upload = client.post(endpoint, files=files)
    assert upload.status_code == 202
    assert len(upload.json()["documents"]) == 200
    following = {"files": ("seguinte.pdf", b"%PDF-1.7\n% seguinte", "application/pdf")}
    assert client.post(endpoint, files=following).status_code == 409

    project_id = path.rsplit("/", 1)[-1]
    last = upload.json()["documents"][-1]["id"]
    with db.db() as conn:
        conn.execute("UPDATE documents SET status='ready' WHERE project=?", (project_id,))
        conn.execute("UPDATE documents SET status='running' WHERE id=?", (last,))
    assert client.post(endpoint, files=following).status_code == 409
    with db.db() as conn:
        conn.execute("UPDATE documents SET status='cancelling' WHERE id=?", (last,))
    assert client.post(endpoint, files=following).status_code == 409
    with db.db() as conn:
        conn.execute("UPDATE documents SET status='failed' WHERE id=?", (last,))
    assert client.post(endpoint, files=following).status_code == 202
    assert len(client.get(endpoint).json()) == 201


def test_cancel_queued_pdf_releases_the_batch_and_keeps_it_for_reprocessing(project, monkeypatch):
    client, path = project
    other = "token-outro-usuario-teste-012345"
    monkeypatch.setenv("THESYS_USERS", db.dump({"teste": TOKEN, "outro": other}))
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((55, 75), "Este PDF de teste contém dados válidos para a nova extração.")
        content = pdf.tobytes()
    files = {"files": ("cancelavel.pdf", content, "application/pdf")}
    endpoint = path + "/documents"
    uploaded = client.post(endpoint, files=files)
    doc = uploaded.json()["documents"][0]["id"]
    cancel = f"/documents/{doc}/cancel"
    assert client.post(cancel, headers={"Authorization": "Bearer " + other}).status_code == 404
    assert client.post(cancel).json() == {"status": "cancelled"}
    assert client.post(cancel).json() == {"status": "cancelled"}
    assert not worker.process_once()
    # Sending the cancelled PDF again restarts its import instead of reporting a duplicate.
    again = client.post(endpoint, files=files)
    assert again.status_code == 202 and again.json()["documents"][0]["status"] == "queued"
    assert not again.json()["documents"][0].get("duplicate")
    assert client.get(f"/documents/{doc}/file").content == content
    assert worker.process_once()
    assert client.get(endpoint).json()[0]["status"] == "ready"
    assert client.post(cancel).status_code == 409


def test_cancelling_running_pdf_stops_the_extractor(project, monkeypatch):
    client, path = project
    endpoint = path + "/documents"
    response = client.post(endpoint, files={"files": ("lento.pdf", b"%PDF-1.7\n", "application/pdf")})
    doc = response.json()["documents"][0]["id"]
    started = Event()
    processes = []
    popen = worker.subprocess.Popen

    def slow_extractor(command, **kwargs):
        if command[1:3] == ["-m", "thesys.pdf"]:
            process = popen([sys.executable, "-c", "import time; time.sleep(15)"], **kwargs)
            processes.append(process)
            started.set()
            return process
        return popen(command, **kwargs)

    monkeypatch.setattr(worker.subprocess, "Popen", slow_extractor)
    with ThreadPoolExecutor(max_workers=1) as executor:
        job = executor.submit(worker.process_once)
        try:
            assert started.wait(timeout=5)
            assert client.post(f"/documents/{doc}/cancel").json() == {"status": "cancelling"}
            assert job.result(timeout=5)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
    assert processes[0].poll() is not None
    assert client.get(endpoint).json()[0]["status"] == "cancelled"
    assert client.get(f"/documents/{doc}/pages/1").status_code == 404


def test_cancelling_during_indexing_discards_partial_vectors(project, monkeypatch):
    client, path = project
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((55, 75), "Este artigo contém texto suficiente para produzir um trecho indexável.")
        files = {"files": ("indexando.pdf", pdf.tobytes(), "application/pdf")}
    doc = client.post(path + "/documents", files=files).json()["documents"][0]["id"]
    indexing, finish = Event(), Event()
    cleared = []
    monkeypatch.setattr(worker, "clear_vectors", lambda project, document: cleared.append((project, document)))

    def paused_index(project, document, rows, *, checkpoint, texts):
        assert rows
        indexing.set()
        assert finish.wait(timeout=5)
        checkpoint()

    monkeypatch.setattr(worker, "index_vectors", paused_index)
    with ThreadPoolExecutor(max_workers=1) as executor:
        job = executor.submit(worker.process_once)
        try:
            assert indexing.wait(timeout=5)
            assert client.post(f"/documents/{doc}/cancel").json() == {"status": "cancelling"}
            assert client.post(f"/documents/{doc}/reprocess").status_code == 409
        finally:
            finish.set()
        assert job.result(timeout=5)
    assert cleared == [(path.rsplit("/", 1)[1], doc)] * 2
    assert client.get(path + "/documents").json()[0]["status"] == "cancelled"
    with db.db() as conn:
        assert not conn.execute("SELECT 1 FROM chunks WHERE document=?", (doc,)).fetchone()


def test_simultaneous_pdf_batches_are_isolated_by_project(project, monkeypatch):
    client, path = project
    started, finish = Event(), Event()
    parse = api.MultiPartParser.parse

    async def delayed(parser):
        if parser.headers.get("x-test-upload") == "slow":
            started.set()
            assert await run_in_threadpool(finish.wait, 8)
        return await parse(parser)

    monkeypatch.setattr(api.MultiPartParser, "parse", delayed)
    files = {"files": ("amostra.pdf", b"%PDF-1.7\n", "application/pdf")}
    other = client.post("/projects", json={"name": "Outro"}).json()["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, path + "/documents", files=files, headers={"x-test-upload": "slow"})
        try:
            assert started.wait(5)
            assert client.post(path + "/documents", files=files).status_code == 409
            assert client.post(f"/projects/{other}/documents", files=files).status_code == 202
        finally:
            finish.set()
        assert first.result(timeout=5).status_code == 202


def test_chunked_pdf_upload_enforces_total_body_limit(project, monkeypatch):
    client, path = project
    monkeypatch.setattr(api, "MAX_UPLOAD", 32)
    endpoint = path + "/documents"
    header = b'--fixture\r\nContent-Disposition: form-data; name="files"; filename="test.pdf"\r\n\r\n%PDF-1.7\n'
    body = iter((header, b"x" * (1024 * 1024 + 4000), b"\r\n--fixture--\r\n"))
    oversized = client.post(endpoint, content=body, headers={"Content-Type": "multipart/form-data; boundary=fixture"})
    assert oversized.status_code == 413
    assert client.get(endpoint).json() == []
    retry = client.post(endpoint, files={"files": ("test.pdf", b"%PDF-1.7\n", "application/pdf")})
    assert retry.status_code == 202


def test_project_upload_reservation_accepts_200_files_across_requests(project):
    client, path = project
    route = path + "/upload-batches"
    endpoint = path + "/documents"
    opened = client.post(route, json={"files": 200})
    assert opened.status_code == 201
    batch = opened.json()["id"]

    def files(start, end):
        return [("files", (f"artigo-{index}.pdf", b"%PDF-1.7\n" + str(index).encode(), "application/pdf"))
                for index in range(start, end)]

    assert client.post(endpoint, files=files(0, 1)).status_code == 409
    part_one = {"X-Thesys-Upload-Batch": batch, "Idempotency-Key": "first"}
    first = client.post(endpoint, headers=part_one, files=files(0, 100))
    assert first.status_code == 202
    assert client.post(endpoint, headers=part_one, files=files(0, 100)).json() == first.json()
    assert client.post(endpoint, headers=part_one, files=files(0, 101)).status_code == 409
    assert client.post(route, json={"files": 1}).status_code == 409
    part_two = {**part_one, "Idempotency-Key": "second"}
    assert client.post(endpoint, headers=part_two, files=files(100, 201)).status_code == 422
    assert client.post(endpoint, headers=part_two, files=files(100, 200)).status_code == 202
    assert len(client.get(endpoint).json()) == 200
    assert client.delete(route + "/" + batch).status_code == 204
    assert client.post(route, json={"files": 1}).status_code == 409


def test_duplicate_pdf_is_identified_by_contents_across_document_types(project):
    client, path = project
    endpoint = path + "/documents"
    content = b"%PDF-1.7\n% Mesmo arquivo."
    batch = [("files", (name, content, "application/pdf")) for name in ("original.pdf", "renomeado.pdf")]
    first, duplicate = client.post(endpoint, files=batch, data={"kind": "thesis"}).json()["documents"]
    assert not first.get("duplicate") and duplicate["duplicate"]
    assert duplicate["id"] == first["id"]
    with db.db() as conn:
        conn.execute("UPDATE documents SET status='ready' WHERE id=?", (first["id"],))
    # A reference article is a different role: it is stored apart and the thesis never answers for it.
    article = client.post(endpoint, files=batch[:1], data={"kind": "article"}).json()["documents"][0]
    assert not article.get("duplicate") and article["id"] != first["id"] and article["kind"] == "article"
    with db.db() as conn:
        conn.execute("UPDATE documents SET status='ready' WHERE id=?", (article["id"],))
    analysis = client.post(path + "/analysis/documents", files=batch[:1]).json()["documents"][0]
    assert analysis["duplicate"] and analysis["id"] == first["id"] and analysis["kind"] == "thesis"


def test_legacy_copies_of_the_thesis_do_not_enter_its_evidence_corpus(project):
    client, path = project
    thesis = client.post(path + "/text", json={"name": "Trecho", "text": "A afirmação (Silva, 2024)."}).json()["id"]
    assert worker.process_once()
    with db.db() as conn:
        conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status)
                        SELECT 'legacy-copy',project,'article','pdf','cópia',sha,'ready' FROM documents WHERE id=?""", (thesis,))
        conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status)
                        SELECT 'reference',project,'article','pdf','fonte','different','ready' FROM documents WHERE id=?""", (thesis,))
    scope = {"document": thesis, "bibliography": "Silva, 2024. Referência."}
    assert client.post(path + "/audits/preview", json=scope).json()["corpus_size"] == 1
    assert client.patch(path, json={"consent": True}).is_success
    run = client.post(path + "/audits", json=scope).json()["id"]
    assert client.get('/audits/' + run).json()["corpus_size"] == 1


@pytest.mark.parametrize("configuration", ['{"teste":', '[]'])
def test_bad_access_configuration_returns_actionable_error(project, monkeypatch, configuration):
    client, _ = project
    monkeypatch.setenv("THESYS_USERS", configuration)
    result = client.get("/projects")
    assert result.status_code == 503
    assert "THESYS_USERS" in result.json()["detail"]
    assert configuration not in result.text
    assert client.get("/health").is_success


def test_resume_keeps_completed_claims_and_can_adopt_first_model_configuration(project, monkeypatch):
    monkeypatch.setenv("AUDIT_CONCURRENCY", "1")
    client, path = project
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert client.patch(path, json={"consent": True}).is_success
    thesis = client.post(path + "/text", json={"name": "Teste", "text": "Duas afirmações."}).json()["id"]
    assert worker.process_once()
    run = "/audits/" + client.post(path + "/audits", json={"document": thesis, "context": "Teste"}).json()["id"]
    assert worker.process_once()
    assert client.get(run).json()["status"] == "paused"
    monkeypatch.setenv("LLM_MODEL", "modelo-testado")
    extracted = []
    processed = []

    def drafts(_run, part):
        extracted.append(part["text"])
        return [{"claim_id": key, "claim": key} for key in ("A", "B")]

    def judge(_run, claim):
        processed.append(claim["claim_id"])
        if processed == ["A", "B"]:
            raise Paused("Orçamento atingido.")
        return indeterminate(claim, "Fonte ausente.")

    monkeypatch.setattr(worker, "draft_claims", drafts)
    monkeypatch.setattr(worker, "audit_claim", judge)
    assert client.post(run + "/resume").is_success
    assert worker.process_once()
    paused = client.get(run + "/results").json()
    assert paused["status"] == "paused" and paused["model"] == "modelo-testado"
    assert paused["pages_processed"] == 0
    assert [item["claim_id"] for item in paused["results"]] == ["A"]
    assert client.post(run + "/resume").is_success
    assert worker.process_once()
    completed = client.get(run + "/results").json()
    assert completed["status"] == "completed" and completed["pages_processed"] == 1
    assert len(completed["results"]) == 2
    assert extracted == ["Duas afirmações."] and processed == ["A", "B", "B"]


def test_cancel_between_paid_calls_prevents_next_request(project, monkeypatch):
    from thesys import llm

    client, path = project
    monkeypatch.setenv("LLM_MODEL", "modelo-testado")
    for key, value in {"LLM_BASE_URL": "https://example.test/v1", "LLM_API_KEY": "fixture",
                       "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(key, value)
    assert client.patch(path, json={"consent": True}).is_success
    thesis = client.post(path + "/text", json={"name": "Teste", "text": "Afirmação."}).json()["id"]
    assert worker.process_once()
    audit = client.post(path + "/audits", json={"document": thesis, "context": "Teste"}).json()["id"]
    assert client.post(f"/audits/{audit}/cancel").is_success

    def unexpected_client(**_kwargs):
        pytest.fail("A auditoria cancelada não deve inicializar o cliente da API.")

    monkeypatch.setattr(llm, "OpenAI", unexpected_client)
    with pytest.raises(Paused, match="interrompida"):
        llm.call(path.rsplit("/", 1)[1], audit, "fixture", "teste", {}, llm.object_schema())
    assert client.get(f"/audits/{audit}/results").json()["usage"]["calls"] == 0


@pytest.mark.parametrize(("http_status", "code", "expected", "attempts", "usage_state"), [
    (401, "sigilo-detalhe-provedor", "rejeitou a autenticação", 1, "failed"),
    (400, "invalid_json_schema", "resposta estruturada", 2, "failed"),
    (429, "insufficient_quota", "cota da API está esgotada", 1, "failed"),
    (429, "rate_limit_exceeded", "limite temporário", 6, "failed"),
    (None, None, "tempo limite", 3, "unknown"),
])
def test_chat_reports_provider_failure_without_exposing_details(project, monkeypatch, caplog, http_status, code,
                                                               expected, attempts, usage_state):
    from thesys import llm

    client, path = project
    for key, value in {"LLM_MODEL": "gpt-5-nano", "LLM_BASE_URL": "https://example.test/v1", "LLM_API_KEY": "fixture",
                       "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(key, value)
    assert client.patch(path, json={"consent": True}).is_success
    uploaded = client.post(path + "/text", json={
        "name": "Teste de conexão", "text": "O teste de conexão registrou o tempo de resposta."
    }).raise_for_status()
    assert uploaded.json()["id"] and worker.process_once()
    attempts_made = []
    outbound = httpx.Request("POST", "https://example.test/v1/chat/completions")

    def complete(**kwargs):
        attempts_made.append(kwargs)
        if http_status is None:
            raise APITimeoutError(request=outbound)
        response = httpx.Response(http_status, request=outbound)
        parameter = "response_format" if code == "invalid_json_schema" else "sigilo-detalhe-provedor"
        raise APIStatusError("sigilo-detalhe-provedor", response=response, body={"code": code, "param": parameter})

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: sdk)
    monkeypatch.setattr(llm, "time", SimpleNamespace(monotonic=llm.time.monotonic, sleep=lambda _: None))
    response = client.post(path + "/chat", headers={"Accept": "application/json"}, json={"question": "Teste de conexão"})
    detail = response.raise_for_status().json()["text"]
    assert expected in detail and "O progresso foi preservado." in detail
    if http_status is not None:
        assert f"HTTP {http_status}" in detail
    if code == "invalid_json_schema":
        assert "step=chat_grounded param=response_format" in caplog.text
    assert "sigilo-detalhe-provedor" not in detail + caplog.text
    assert len(attempts_made) == attempts
    with db.db() as conn:
        assert [row[0] for row in conn.execute("SELECT status FROM usage")] == [usage_state] * attempts


def test_cache_is_partitioned_by_project_and_model_revision(project, monkeypatch):
    from thesys import llm

    client, path = project
    key = path.rsplit("/", 1)[1]
    assert client.patch(path, json={"consent": True}).is_success
    other = client.post("/projects", json={"name": "Outro"}).json()["id"]
    monkeypatch.setenv("LLM_MODEL", "modelo")
    monkeypatch.setenv("LLM_MODEL_REVISION", "2026-12-01")
    prompt = {"evidence": "Trecho local."}
    cache_key, found = llm.cached_response(key, "chat", "1", prompt)
    assert found is None
    llm.save_response(key, cache_key, {"text": "Resposta validada."})
    assert llm.cached_response(key, "chat", "1", prompt)[1] == {"text": "Resposta validada."}
    assert llm.cached_response(other, "chat", "1", prompt)[1] is None
    assert llm.cached_response(key, "chat", "1", {"evidence": "Fonte diferente."})[1] is None
    monkeypatch.setenv("LLM_MODEL_REVISION", "2026-12-02")
    assert llm.cached_response(key, "chat", "1", prompt)[1] is None


@pytest.mark.parametrize(("base", "destination", "headers"), [
    (" https://api.openai.com/ ", "https://api.openai.com/v1/chat/completions", (None, None)),
    ("https://api.openai.com/v1/chat/completions/", "https://api.openai.com/v1/chat/completions", ("proj_thesys", "org_thesys")),
    ("https://example.test/custom/chat/completions", "https://example.test/custom/chat/completions", (None, None)),
])
def test_provider_routes_sdk_request_and_uses_only_explicit_openai_project(project, monkeypatch, base, destination, headers):
    import httpx2

    from thesys import llm

    client, path = project
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj_ambient")
    monkeypatch.setenv("OPENAI_ORG_ID", "org_ambient")
    for name, value in {"LLM_BASE_URL": base, "LLM_MODEL": "  gpt-5-nano  ", "LLM_API_KEY": "fixture",
                        "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(name, value)
    if "/chat/completions" in base:
        monkeypatch.setenv("LLM_OPENAI_PROJECT_ID", "proj_thesys")
        monkeypatch.setenv("LLM_OPENAI_ORG_ID", "org_thesys")
    else:
        monkeypatch.delenv("LLM_OPENAI_PROJECT_ID", raising=False)
        monkeypatch.delenv("LLM_OPENAI_ORG_ID", raising=False)
    seen = []

    def complete(request):
        seen.append(json.loads(request.content)["model"])
        assert str(request.url) == destination
        assert (request.headers.get("OpenAI-Project"), request.headers.get("OpenAI-Organization")) == headers
        return httpx2.Response(200, json={"choices": [{"message": {"content": '{"status":"ok"}'}, "finish_reason": "stop"}],
                                          "usage": {"prompt_tokens": 10, "completion_tokens": 3}})

    sdk = llm.OpenAI
    with httpx2.Client(transport=httpx2.MockTransport(complete)) as transport:
        monkeypatch.setattr(llm, "OpenAI", lambda **opts: sdk(http_client=transport, **opts))
        assert client.post(path + "/llm/check").json()["status"] == "ok"
    assert seen == ["gpt-5-nano"]


def test_provider_404_names_extraction_setting_and_rechecks_after_key_change(project, monkeypatch):
    from thesys import llm

    client, path = project
    for name, value in {"LLM_BASE_URL": "https://api.openai.com/v1", "LLM_MODEL": "gpt-5-nano",
                        "LLM_CLAIMS_MODEL": "modelo-indisponivel", "LLM_API_KEY": "fixture",
                        "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0",
                        "LLM_CLAIMS_PRICE_INPUT": "0", "LLM_CLAIMS_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(name, value)
    sent = []

    def complete(**request):
        sent.append(request["model"])
        if request["model"] != "gpt-5-nano":
            outbound = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
            response = httpx.Response(404, request=outbound)
            raise APIStatusError("detalhe-privado", response=response, body={"code": "model_not_found"})
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content='{"status":"ok"}'))])

    monkeypatch.setattr(llm, "OpenAI", lambda **_: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
    checked = client.post(path + "/llm/check").raise_for_status().json()
    assert checked["status"] == "failed"
    assert "LLM_CLAIMS_MODEL" in checked["detail"] and "HTTP 404" in checked["detail"]
    assert "detalhe-privado" not in checked["detail"] and sent == ["gpt-5-nano", "modelo-indisponivel"]
    monkeypatch.setenv("LLM_API_KEY", "fixture-rotated")
    assert client.get(path + "/llm").raise_for_status().json()["status"] == "untested"


@pytest.mark.parametrize("recorded", [False, True])
def test_resume_404_audit_with_corrected_model(project, monkeypatch, recorded):
    from thesys import llm

    client, path = project
    for name, value in {"LLM_BASE_URL": "https://example.test/v1", "LLM_MODEL": "antigo",
                        "LLM_API_KEY": "fixture", "LLM_BUDGET_USD": "1",
                        "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(name, value)
    assert client.patch(path, json={"consent": True}).is_success
    thesis = client.post(path + "/text", json={"name": "Teste", "text": "O tratamento aumentou a retenção."}).json()["id"]
    assert worker.process_once()
    audit = client.post(path + "/audits", json={"document": thesis}).raise_for_status().json()["id"]
    attempts = []

    def complete(**request):
        attempts.append(request["model"])
        if request["model"] == "antigo":
            outbound = httpx.Request("POST", "https://example.test/v1/chat/completions")
            raise APIStatusError("not found", response=httpx.Response(404, request=outbound), body={"code": "model_not_found"})
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3),
                               choices=[SimpleNamespace(message=SimpleNamespace(content='{"claims":[]}'))])

    monkeypatch.setattr(llm, "OpenAI", lambda **_: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
    assert worker.process_once()
    run = f"/audits/{audit}"
    failed = client.get(run).json()
    assert failed["status"] == "aguardando_provedor" and "LLM_MODEL" in failed["error"] and attempts == ["antigo"]
    if recorded:
        with db.db() as conn:
            conn.execute("UPDATE usage SET status='recorded' WHERE run=?", (audit,))
    monkeypatch.setenv("LLM_MODEL", "corrigido")
    assert client.post(run + "/resume").is_success and worker.process_once()
    resumed = client.get(run).json()
    assert resumed["status"] == "completed" and resumed["model"] == "corrigido" and attempts == ["antigo", "corrigido"]


@pytest.mark.parametrize("state", ["cancelled", "failed"])
def test_sending_a_cancelled_or_failed_pdf_again_requeues_it(project, state):
    client, path = project
    endpoint = path + "/documents"
    content = b"%PDF-1.7\n% Artigo cancelado."
    first = client.post(endpoint, files=[("files", ("a.pdf", content, "application/pdf"))],
                        data={"kind": "article"}).json()["documents"][0]
    with db.db() as conn:
        conn.execute("UPDATE documents SET status=?, error='x' WHERE id=?", (state, first["id"]))
    again = client.post(endpoint, files=[("files", ("a.pdf", content, "application/pdf"))],
                        data={"kind": "article"}).json()["documents"][0]
    assert not again.get("duplicate") and again["id"] == first["id"] and again["status"] == "queued"

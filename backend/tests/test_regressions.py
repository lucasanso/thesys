import pytest
from fastapi.testclient import TestClient

from thesys import db, worker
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
    files = [("files", (f"text-{i}.pdf", b"", "application/pdf")) for i in range(11)]
    assert client.post(path + "/documents", files=files).status_code == 400
    assert client.get(path + "/documents").json() == []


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
    with pytest.raises(Paused, match="interrompida"):
        llm.call(path.rsplit("/", 1)[1], audit, "fixture", "teste", {}, llm.object_schema())
    assert client.get(f"/audits/{audit}/results").json()["usage"]["calls"] == 0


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

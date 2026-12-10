import json
from types import SimpleNamespace

import pymupdf
from fastapi.testclient import TestClient

from thesys import api, audit, db, deep_analysis, llm, retrieval, worker

AUTH = {"Authorization": "Bearer local-test-deep-analysis-token-a"}
CLAIM = "Os voluntários tiveram melhora de 30% na acurácia."
EVIDENCE = "The volunteers achieved a 7% increase in accuracy during the trial."


def configure(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", db.dump({"local": AUTH["Authorization"][7:]}))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)


def test_deep_analysis_accepts_only_the_target_and_keeps_english_evidence(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "local-fixture")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_PRICE_INPUT", "0")
    monkeypatch.setenv("LLM_PRICE_OUTPUT", "0")
    captured = []

    def complete(**request):
        payload = json.loads(request["messages"][1]["content"])
        captured.append(payload)
        if "thesis_excerpt" in payload:
            result = {"claims": [{"quote": CLAIM.replace("30% na", "30%\n na"), "claim": CLAIM, "citation": ""}]}
        elif "excerpts" in payload:
            assert payload["excerpts"] == []
            result = {"text": "Uma opção de título é Avaliação das medidas no estudo."}
        else:
            row = next(item for item in payload["sources"] if EVIDENCE in item["text"])
            result = {"verdict": "contraditória", "rationale": "O artigo indica aumento de 7%, enquanto o trecho afirma 30%.",
                      "recommendation": "Confira o valor antes de citar o artigo.", "evidence": [{"chunk_id": row["chunk_id"], "quote": EVIDENCE}],
                      "needs_review": True, "issue_types": [], "missing_information": []}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=60, completion_tokens=20),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: sdk)

    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Verificação bilíngue"}).json()["id"]
        path = f"/projects/{project}"
        assert client.patch(path, json={"consent": True}).is_success
        general = client.post(path + "/chat", headers={"Accept": "application/json"}, json={"question": "Sugira um título"}).json()
        assert "Uma opção de título" in general["text"] and general["evidence"] == []
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), EVIDENCE)
            content = pdf.tobytes()
        article = client.post(path + "/documents", files={"files": ("english.pdf", content, "application/pdf")}).json()["documents"][0]["id"]
        target = client.post(path + "/analysis/text", json={"name": "Texto em português", "text": CLAIM}).json()["id"]
        assert worker.process_once() and worker.process_once()
        with db.db() as conn:
            candidate = conn.execute("SELECT id FROM chunks WHERE document=?", (article,)).fetchone()[0]

        def semantic(project_id, query, documents, limit):
            assert project_id == project and "voluntários" in query and documents == [article]
            return [candidate]

        monkeypatch.setattr(retrieval, "semantic_ids", semantic)
        queued = client.post(path + "/analysis", json={"document": target, "material_kind": "thesis", "language": "pt"})
        assert queued.status_code == 202
        assert worker.process_once()
        run = f"/audits/{queued.json()['id']}"
        report = client.get(run + "/results").json()
        assert report["status"] == "completed" and report["scope"]["mode"] == "deep"
        assert report["scope"]["material_kind"] == "thesis" and report["scope"]["language"] == "pt"
        assert report["comparison"]["verdict"] == "contraditória"
        finding, = report["results"]
        assert finding["quote"] == CLAIM and finding["location"]["end"] == len(CLAIM)
        assert finding["evidence"][0]["quote"] == EVIDENCE
        assert finding["confidence"]["score"] is not None
        assert report["articles"][0]["document"] == article
        assert report["style"]["results"][0]["estimate"] is None
        assert client.get(path + "/audits").json()[0]["scope"]["language"] == "pt"
        assert len(client.get(path + "/chat").json()) == 1
        assert len(captured) == 4


def test_resuming_an_extraction_with_invalid_locations_keeps_valid_claims_and_finishes(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "fixture")
    valid = "A segunda página apresenta os métodos usados na análise."
    invalid = "A taxa foi de 99% no grupo monitorado."
    attempts = []

    def extract(project, run, name, instruction, payload, schema):
        attempts.append(payload["thesis_excerpt"])
        if len(attempts) <= 2:
            return {"claims": [{"claim": invalid, "quote": invalid, "citation": ""}]}
        return {"claims": [{"claim": valid, "quote": valid, "citation": "Autor inexistente, 2020"},
                           {"claim": invalid, "quote": invalid, "citation": ""}]}

    monkeypatch.setattr(audit, "call", extract)
    monkeypatch.setattr(deep_analysis, "retrieve", lambda *args, **kwargs: [])

    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Recuperação de extração"}).json()["id"]
        path = f"/projects/{project}"
        assert client.patch(path, json={"consent": True}).is_success
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), "A amostra incluiu quarenta voluntários durante o experimento.")
            article = pdf.tobytes()
        client.post(path + "/documents", files={"files": ("artigo.pdf", article, "application/pdf")}).raise_for_status()
        assert worker.process_once()
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), "A taxa foi de 10% no grupo monitorado durante a intervenção.")
            pdf.new_page().insert_text((45, 70), valid)
            target = pdf.tobytes()
        upload = client.post(path + "/analysis/documents", files={"files": ("tese.pdf", target, "application/pdf")})
        document = upload.raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        queued = client.post(path + "/analysis", json={"document": document, "material_kind": "thesis"})
        report = f"/audits/{queued.json()['id']}"

        def previous_failure(*args):
            raise llm.Paused("A extração de afirmações retornou localizações inválidas.")

        with monkeypatch.context() as previous:
            previous.setattr(worker, "draft_claims", previous_failure)
            assert worker.process_once()
        assert client.get(report + "/results").json()["status"] == "paused"
        assert client.post(report + "/resume").status_code == 202 and worker.process_once()
        result = client.get(report + "/results").json()
        assert result["status"] == "completed" and result["pages_processed"] == 2
        assert len(attempts) == 4
        pending = [row for row in result["results"] if row.get("extraction_status") == "localizacao_nao_confirmada"]
        assert {row["location"]["page"] for row in pending} == {1, 2}
        assert all(row["verdict"] == "indeterminada" and not row["evidence"] and row["needs_review"] for row in pending)
        grounded, = [row for row in result["results"] if row not in pending]
        assert grounded["quote"] == valid and grounded["location"]["page"] == 2 and grounded["citation"] == ""
        assert invalid not in client.get(report + "/export/json").text


def test_empty_library_allows_local_style_without_model_or_consent(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Somente estilo"}).json()["id"]
        path = f"/projects/{project}/analysis"
        sample = "The groups were measured using the same sequence and the readings were registered for all participants. " * 12
        document = client.post(path + "/text", json={"name": "English sample", "text": sample}).json()["id"]
        assert worker.process_once()
        queued = client.post(path, json={"document": document, "material_kind": "article"})
        assert queued.status_code == 202 and worker.process_once()
        report = client.get(f"/audits/{queued.json()['id']}/results").json()
        assert report["status"] == "completed" and report["scope"]["language"] == "en"
        assert report["comparison"]["verdict"] == "indeterminada" and not report["articles"]
        assert report["style"]["results"][0]["score"] is not None
        assert report["usage"]["calls"] == 0


def test_sections_cover_disjoint_ranges_in_a_200_page_thesis(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Seções do doutorado"}).json()["id"]
        path = f"/projects/{project}/analysis"
        with pymupdf.open() as pdf:
            for number in range(1, 201):
                page = pdf.new_page()
                if number != 3:
                    page.insert_text((44, 72), f"Página física {number} do material com texto suficiente para validação.")
            content = pdf.tobytes()
        uploaded = client.post(path + "/documents", files={"files": ("tese.pdf", content, "application/pdf")})
        assert uploaded.status_code == 202 and worker.process_once()
        doc = uploaded.json()["documents"][0]["id"]
        editor = f"{path}/documents/{doc}/sections"
        assert client.get(editor).json() == {"pages": 200, "sections": []}
        intro = {"id": "intro", "title": "Introdução", "pages": "1–2, 199-200"}
        assert client.put(editor, json={"sections": [intro, {"id": "x", "title": "Outra", "pages": "2-4"}]}).status_code == 422
        assert client.put(editor, json={"sections": [{**intro, "pages": "200-201"}]}).status_code == 422
        saved = client.put(editor, json={"sections": [intro, {"id": "development", "title": "Desenvolvimento", "pages": "3-198"}]})
        assert saved.is_success and client.get(editor).json() == saved.json()
        assert client.post(path, json={"document": doc, "section_id": "unsaved"}).status_code == 422
        request = {"document": doc, "section_id": "intro"}
        headers = {"Idempotency-Key": "section-run"}
        response = client.post(path, headers=headers, json=request)
        assert response.status_code == 202 and worker.process_once()
        ran = response.json()["id"]
        assert client.post(path, headers=headers, json=request).json()["id"] == ran
        assert client.put(editor, json={"sections": [{**intro, "pages": "1-2, 200"}]}).is_success
        assert client.post(path, headers=headers, json=request).status_code == 409
        report = client.get(f"/audits/{ran}/results").json()
        assert report["status"] == "completed" and report["pages_processed"] == report["pages_in_scope"] == 4
        assert {row["location"]["page"] for row in report["results"]} == {1, 2, 199, 200}
        assert {row["page"] for row in report["style"]["results"]} == {1, 2, 199, 200}
        assert report["scope"]["material_kind"] == "thesis" and report["scope"]["section"]["title"] == "Introdução"
        assert client.get(f"/projects/{project}/audits").json()[0]["scope"]["section"]["title"] == "Introdução"

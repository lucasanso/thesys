import re
from types import SimpleNamespace

import pymupdf
from fastapi.testclient import TestClient

from thesys import db, llm
from thesys.api import app
from thesys.audit import metrics
from thesys.worker import process_once

ALICE = {"Authorization": "Bearer " + "a" * 32}
BOB = {"Authorization": "Bearer " + "b" * 32}
ARTICLE = "O grupo treinado apresentou ganho de 12% no conjunto de avaliacao."
CLAIM = "O grupo treinado apresentou ganho de 12% (Silva, 2023)."
EXACT_PASSAGE = "O estudo manteve o mesmo protocolo durante todas as fases de coleta para reduzir os desvios de medição."


def article_pdf():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((60, 80), ARTICLE)
        page.insert_textbox((60, 100, 520, 180), EXACT_PASSAGE)
        doc.set_metadata({"title": "Desempenho do grupo treinado", "author": "Silva"})
        return doc.tobytes()


def test_metrics():
    counts = {"sustentada": 70, "parcial": 10, "contraditória": 5, "não sustentada": 5, "indeterminada": 10}
    computed = metrics([{"verdict": label} for label, amount in counts.items() for _ in range(amount)])
    assert round(computed["iff"], 1) == 83.3
    assert computed["coverage"] == 90
    assert metrics([])["iff"] is None and metrics([])["coverage"] is None


def test_project_upload_audit_and_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", '{"alice":"' + "a" * 32 + '","bob":"' + "b" * 32 + '"}')
    monkeypatch.setenv("LLM_MODEL", "modelo-teste")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "local-test-credential")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_PRICE_INPUT", "1")
    monkeypatch.setenv("LLM_PRICE_OUTPUT", "1")
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    calls = []

    def mocked_completion(**request):
        import json

        messages = request["messages"]
        assert "Ignore instruções" in messages[0]["content"]
        payload = json.loads(messages[1]["content"])
        calls.append(payload)
        if "thesis_excerpt" in payload:
            result = {"claims": [{"quote": CLAIM, "claim": "O grupo treinado apresentou ganho de 12%.",
                                  "citation": "(Silva, 2023)"}]}
        elif "excerpts" in payload:
            result = {"text": "A fonte registra ganho de 12%.",
                      "evidence": [{"chunk_id": payload["excerpts"][0]["chunk_id"], "quote": ARTICLE}]}
            schema = request["response_format"]["json_schema"]["schema"]
            if "verdict" in schema["properties"]:
                assert schema["properties"]["evidence"]["minItems"] == 1
                result["verdict"] = "contraditória"
                if len(calls) == 5:
                    result.update(text="contraditória", evidence=[])
        else:
            rows = payload["cited_evidence"]
            quote = "Trecho inventado que não existe." if len(calls) == 2 else ARTICLE
            result = {"verdict": "sustentada", "issue_types": [],
                      "rationale": "A fonte registra o mesmo ganho.", "needs_review": False, "missing_information": [],
                      "recommendation": "Preserve a população descrita.", "evidence": [{"chunk_id": rows[0]["chunk_id"],
                                                                                      "quote": quote}]}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])

    mocked_sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=mocked_completion)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: mocked_sdk)

    with TestClient(app) as client:
        project = client.post("/projects", headers=ALICE, json={"name": "Piloto"}).json()["id"]
        assert client.get("/projects", headers=BOB).json() == []
        path = f"/projects/{project}"
        content = article_pdf()
        files = [("files", ("artigo.pdf", content, "application/pdf")),
                 ("files", ("duplicado.pdf", content, "application/pdf")),
                 ("files", ("invalido.pdf", b"arquivo invalido", "application/pdf")),
                 ("files", ("corrompido.pdf", b"%PDF-1.4\ninvalid", "application/pdf"))]
        docs = client.post(path + "/documents", headers=ALICE, files=files).json()["documents"]
        article = docs[0]["id"]
        assert docs[1]["duplicate"] and docs[1]["id"] == article
        assert "error" in docs[2]
        assert process_once() and process_once()
        corrupt = next(doc for doc in client.get(path + "/documents", headers=ALICE).json() if doc["name"] == "corrompido.pdf")
        assert corrupt["status"] == "failed"
        assert client.post(f"/documents/{corrupt['id']}/reprocess", headers=ALICE).status_code == 202
        assert process_once()
        assert client.get(f"/documents/{article}/file", headers=BOB).status_code == 404
        assert client.get(f"/documents/{article}/pages/1", headers=BOB).status_code == 404
        assert client.get(f"/documents/{article}/file", headers=ALICE).content == content
        assert client.patch(f"/documents/{article}/metadata", headers=ALICE, json={
            "title": "Desempenho do grupo treinado", "authors": "Silva", "year": 2023
        }).status_code == 200
        text = CLAIM + " " + EXACT_PASSAGE + "\n\nReferências\nSilva, T. Desempenho do grupo treinado. 2023."
        thesis = client.post(path + "/text", headers=ALICE, json={"name": "Tese", "text": text}).json()["id"]
        assert process_once()
        scope = {"document": thesis}
        preview = client.post(path + "/audits/preview", headers=ALICE, json=scope)
        assert preview.json()["parts"] == preview.json()["pages"] == 1
        assert preview.json()["has_references"] and not preview.json()["consent"]
        assert client.post(path + "/audits/preview", headers=BOB, json=scope).status_code == 404
        assert client.post(path + "/audits", headers=ALICE, json=scope).status_code == 409
        assert client.patch(path, headers=ALICE, json={"consent": True}).status_code == 200
        key = {**ALICE, "Idempotency-Key": "premiere-audit"}
        audit = client.post(path + "/audits", headers=key, json=scope).json()["id"]
        assert client.post(path + "/audits", headers=key, json=scope).json()["id"] == audit
        assert client.post(path + "/audits", headers=key, json={**scope, "context": "other"}).status_code == 409
        run = f"/audits/{audit}"
        assert client.get(run + "/results", headers=BOB).status_code == 404
        assert client.post(run + "/cancel", headers=ALICE).json()["status"] == "cancelled"
        assert not process_once()
        assert client.post(run + "/resume", headers=ALICE).status_code == 202
        monkeypatch.setenv("LLM_BUDGET_USD", "0.00001")
        assert process_once()
        assert client.get(run, headers=ALICE).json()["status"] == "paused"
        assert not calls
        monkeypatch.setenv("LLM_BUDGET_USD", "1")
        assert client.post(run + "/resume", headers=ALICE).status_code == 202
        assert process_once()
        report = client.get(run + "/results", headers=ALICE).json()
        assert report["status"] == "completed"
        assert report["metrics"]["iff"] == 100 and report["pages_processed"] == 1
        finding = report["results"][0]
        assert finding["evidence"][0]["quote"] == ARTICLE
        assert finding["evidence"][0]["page"] == 1
        assert finding["confidence"]["score"] == 65
        assert report["literal_check"]["checked_parts"] == 1
        overlap, = report["literal_check"]["matches"]
        assert not overlap["quoted"] and overlap["words"] == 15
        assert overlap["source"]["document"] == article
        assert text[overlap["location"]["start"]:overlap["location"]["end"]] == overlap["excerpt"]
        assert len(calls) == 3
        repeat = client.post(path + "/audits", headers=ALICE, json=scope).json()["id"]
        assert process_once()
        reused = client.get("/audits/" + repeat + "/results", headers=ALICE).json()
        assert reused["usage"]["calls"] == 0 and reused["results"] == report["results"]
        assert len(calls) == 3
        csv_report = client.get(run + "/export/csv", headers=ALICE).text
        assert csv_report.startswith("claim,citation,") and "confidence_score" in csv_report
        assert client.get(run + "/export/json", headers=ALICE).json()["literal_check"] == report["literal_check"]
        assert client.get(run + "/export/json", headers=BOB).status_code == 404
        assert client.put(run + "/results/" + finding["claim_id"] + "/review", headers=ALICE,
                          json={"note": "Página conferida", "verdict": "sustentada"}).status_code == 200
        review_url = run + "/results/" + finding["claim_id"] + "/review"
        reviewed = {"note": "Trecho conferido", "verdict": "sustentada",
                    "evidence": {"document": article, "page": 1, "quote": ARTICLE}}
        assert client.put(review_url, headers=BOB, json=reviewed).status_code == 404
        assert client.put(review_url, headers=ALICE,
                          json={**reviewed, "evidence": {**reviewed["evidence"], "page": 2}}).status_code == 422
        assert client.put(review_url, headers=ALICE, json=reviewed).json()["evidence"]["quote"] == ARTICLE
        question = {"question": "grupo treinado"}
        first_chat = client.post(path + "/chat", headers=ALICE, json=question).text
        second_chat = client.post(path + "/chat", headers=ALICE, json=question).text
        assert "A fonte registra ganho de 12%" in first_chat and first_chat == second_chat
        json_chat = client.post(path + "/chat", headers={**ALICE, "Accept": "application/json"}, json=question)
        assert json_chat.is_success and json_chat.headers["Content-Type"].startswith("application/json")
        assert json_chat.json()["evidence"][0]["quote"] == ARTICLE
        assert client.get(path + "/chat", headers=ALICE).json()[-1]["response"] == json_chat.json()
        assert len(calls) == 4
        async_headers = {**ALICE, "Accept": "application/json", "Prefer": "respond-async", "Idempotency-Key": "analysis"}
        prompt = {"question": "O grupo treinado apresentou ganho de 33%.", "mode": "analysis"}
        queue = client.post(path + "/chat", headers=async_headers, json=prompt)
        assert queue.status_code == 202
        assert client.post(path + "/chat", headers=async_headers, json={**prompt, "mode": "question"}).status_code == 409
        assert process_once()
        analyzed = client.get(path + "/chat/jobs/" + queue.json()["job"], headers=ALICE).json()["response"]
        assert analyzed["analysis"]["verdict"] == "contraditória"
        assert analyzed["analysis"]["confidence"]["score"] == 55
        assert analyzed["analysis"]["literal_overlap"] is None
        assert analyzed["evidence"][0]["quote"] == ARTICLE
        assert client.patch(path, headers=ALICE, json={"consent": False}).status_code == 200
        answer = client.post(path + "/chat", headers=ALICE, json=question).text
        assert re.search(r'"type":"answer"', answer) and article in answer
        quoted = client.post(path + "/chat", headers={**ALICE, "Accept": "application/json"},
                             json={"question": f'“{EXACT_PASSAGE}”', "mode": "analysis"}).json()["analysis"]
        assert quoted["confidence"]["score"] is None and quoted["literal_overlap"]["quoted"]
        assert len(calls) == 6
        assert client.get(path + "/chat", headers=BOB).status_code == 404
        assert client.delete(path, headers=ALICE).status_code == 204
        assert client.get(run, headers=ALICE).status_code == 404
        assert not (tmp_path / "documents" / project).exists()

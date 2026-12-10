import json
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pymupdf
from fastapi.testclient import TestClient

from thesys import api, db, llm, worker


def test_comparison_processes_entire_material_and_sources_outside_chat(tmp_path, monkeypatch):
    token = "comparison-test-token-a123456789"
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", db.dump({"alice": token, "bob": "comparison-test-token-b123456789"}))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.setenv("LLM_MODEL", "comparison-test")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "local-fixture")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_PRICE_INPUT", "0")
    monkeypatch.setenv("LLM_PRICE_OUTPUT", "0")
    captured = []

    def complete(**request):
        payload = json.loads(request["messages"][1]["content"])
        captured.append(payload)
        source = next((row for row in payload["sources"] if "O resultado final foi de sete unidades." in row["text"]), None)
        contradicted = source is not None and "trinta unidades" in payload["material"]
        verdict = "contraditória" if contradicted else "indeterminada"
        source = source or payload["sources"][0]
        quote = "O resultado final foi de sete unidades." if contradicted else source["text"].strip()[:30]
        result = {"verdict": verdict, "rationale": "O valor informado diverge do valor encontrado." if contradicted else
                  "O trecho contém contexto, sem evidência conclusiva.", "recommendation": "Confira os valores.",
                  "evidence": [{"chunk_id": source["chunk_id"], "quote": quote}], "needs_review": False,
                  "issue_types": [], "missing_information": []}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=70, completion_tokens=20),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: sdk)

    with TestClient(api.app, headers={"Authorization": "Bearer " + token}) as client:
        project = client.post("/projects", json={"name": "Comparação"}).json()["id"]
        base = f"/projects/{project}"
        path = base + "/analysis"
        material = "Início do material. " + "Contexto experimental com condições controladas. " * 63 + "O ganho foi de trinta unidades. Fim do material."
        source = "Começo da primeira fonte. " + "Detalhes do protocolo e da coleta de dados. " * 128 + "\n\nReferências\nFim da primeira fonte."
        target = client.post(path + "/text", json={"name": "Material", "text": material}).json()["id"]
        first = client.post(path + "/text", json={"name": "Fonte longa", "text": source}).json()["id"]
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 75), "A coleta de dados cobriu duas etapas do protocolo experimental.")
            pdf.new_page().insert_text((40, 75), "Conclusão do estudo. O resultado final foi de sete unidades.")
            pdf_bytes = pdf.tobytes()
        word = BytesIO()
        with ZipFile(word, "w") as archive:
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             '<w:body><w:p><w:r><w:t>Informação de controle adicional registrada no relatório Word.</w:t></w:r></w:p></w:body></w:document>')
        upload = client.post(path + "/documents", files=[("files", ("Relatório.pdf", pdf_bytes, "application/pdf")),
                                                        ("files", ("Controle.docx", word.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))])
        assert upload.status_code == 202
        second, third = (doc["id"] for doc in upload.json()["documents"])
        selected = {"document": target, "sources": [first, second, third]}
        assert client.post(path, json=selected).status_code == 409
        assert client.patch(base, json={"consent": True}).is_success
        assert client.post(path, json=selected).status_code == 422
        for _ in range(4):
            assert worker.process_once()
        assert client.post(path, json={**selected, "sources": [target]}).status_code == 422
        assert client.post(base + "/chat", json={"question": "Fazer análise", "mode": "analysis"}).status_code == 422
        headers = {"Idempotency-Key": "comparison-fixture"}
        queued = client.post(path, json=selected, headers=headers)
        assert queued.status_code == 202
        run = queued.json()["id"]
        assert client.post(path, json=selected, headers=headers).json()["id"] == run
        assert client.post(path, json={**selected, "sources": [first]}, headers=headers).status_code == 409
        assert worker.process_once()
        report = client.get(f"/audits/{run}/results").json()
        assert report["status"] == "completed" and report["scope"]["mode"] == "analysis"
        assert report["pages_processed"] == 1 and report["scope"]["source_pages"] == 4
        assert report["scope"]["source_batches"] >= 2
        assert len(captured) == report["total"] * report["scope"]["source_batches"]
        assert "".join(dict.fromkeys(payload["material"] for payload in captured)) == material
        for target_text in {payload["material"] for payload in captured}:
            covered = "\n".join(row["text"] for payload in captured if payload["material"] == target_text for row in payload["sources"])
            assert all(marker in covered for marker in ("Começo da primeira fonte", "Referências", "Fim da primeira fonte",
                                                        "duas etapas", "sete unidades", "relatório Word"))
        assert report["comparison"]["verdict"] == "contraditória"
        assert report["comparison"]["confidence"]["score"] is not None
        evidence = next(row["evidence"][0] for row in report["results"] if row["verdict"] == "contraditória")
        assert evidence["document"] == second and evidence["page"] == 2
        assert client.get(f"/audits/{run}/export/csv").status_code == 200
        assert client.get(f"/audits/{run}/export/json").json()["comparison"] == report["comparison"]
        assert client.get(base + "/chat").json() == []
        assert client.get(f"/audits/{run}/results", headers={"Authorization": "Bearer comparison-test-token-b123456789"}).status_code == 404

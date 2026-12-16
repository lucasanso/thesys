"""Opt-in smoke test against an isolated Qdrant server and the real local models."""
import json
import os

import pymupdf
import pytest
from fastapi.testclient import TestClient

from thesys import db, retrieval
from thesys.api import app
from thesys.reindex import rebuild
from thesys.worker import process_once

THESYS_TEST_QDRANT_URL = os.environ.get("THESYS_TEST_QDRANT_URL")


@pytest.mark.skipif(not THESYS_TEST_QDRANT_URL, reason="Requires a dedicated Qdrant test server")
def test_pdf_to_semantic_chat(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("QDRANT_URL", THESYS_TEST_QDRANT_URL)
    monkeypatch.setenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3-int8")
    token = "vector-test-researcher-token"
    monkeypatch.setenv("THESYS_USERS", json.dumps({"researcher": token}))
    monkeypatch.delenv("LLM_MODEL", raising=False)
    retrieval.vector_client.cache_clear()
    # Same language, no shared word: the passage can only be found by meaning. A question in another language than
    # the article is covered by test_cross_language_chat_uses_the_translated_question.
    quote = "Trees sequester carbon dioxide through photosynthesis."
    query = "How can forests remove CO2 from the atmosphere?"

    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 80), quote)
        content = pdf.tobytes()
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        project = client.post("/projects", json={"name": "Vector smoke test"}).json()["id"]
        try:
            path = "/projects/" + project
            imported = client.post(path + "/documents", files={"files": ("article.pdf", content, "application/pdf")})
            document = imported.json()["documents"][0]["id"]
            assert process_once()
            assert client.get(path + "/documents").json()[0]["status"] == "ready"
            collection = retrieval.vector_client().get_collection(retrieval.COLLECTION)
            assert collection.config.params.vectors.size == 1024
            before = retrieval.semantic_ids(project, query, [document], 10)
            assert before
            retrieval.clear_vectors(project)
            assert retrieval.semantic_ids(project, query, [document], 10) == []
            assert rebuild(project) == (1, 1)
            assert retrieval.semantic_ids(project, query, [document], 10) == before
            expression = " OR ".join(f'"{term}"' for term in retrieval.tokenize(query))
            with db.db() as conn:
                matches = conn.execute("SELECT count(*) FROM lexical WHERE lexical MATCH ? AND project=?",
                                       (expression, project)).fetchone()[0]
                assert matches == 0
            focused, = retrieval.retrieve(project, query, [document], passage_size=1400)
            assert (focused["document"], focused["page"], focused["text"]) == (document, 1, quote)
            answer = client.post(path + "/chat", json={"question": query}).text
            events = [json.loads(line[6:]) for line in answer.splitlines() if line.startswith("data: ")]
            evidence = next(event["evidence"] for event in events if event["type"] == "answer")
            assert len(evidence) == 1
            assert (evidence[0]["document"], evidence[0]["page"], evidence[0]["quote"]) == (document, 1, quote)
        finally:
            client.delete("/projects/" + project, headers={"X-Thesys-Confirm-Token": token}).raise_for_status()
            retrieval.vector_client.cache_clear()


@pytest.mark.skipif(not THESYS_TEST_QDRANT_URL, reason="Requires a dedicated Qdrant test server")
def test_cross_language_chat_uses_the_translated_question(tmp_path, monkeypatch):
    """A question in English about a Portuguese article: the reranker scores the pair low, so the chat must search
    with the question translated into the article's language before it gives up."""
    from thesys import chat_answers, judgment
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("QDRANT_URL", THESYS_TEST_QDRANT_URL)
    monkeypatch.setenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3-int8")
    token = "vector-test-researcher-token"
    monkeypatch.setenv("THESYS_USERS", json.dumps({"researcher": token}))
    for key, value in {"LLM_MODEL": "fixture", "LLM_BASE_URL": "https://example.test/v1", "LLM_API_KEY": "local-fixture",
                       "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(key, value)
    retrieval.vector_client.cache_clear()
    quote = "A vegetação arbórea sequestra dióxido de carbono por meio da fotossíntese."
    question = "How can forests remove CO2 from the atmosphere?"
    translations = []

    def translate(run, claim, language):
        translations.append(language)
        return "Como as florestas retiram o dióxido de carbono da atmosfera?"

    def answer(project, run, name, instruction, payload, schema, **kwargs):
        excerpt = next(item for item in payload["knowledge_excerpts"] if "fotossíntese" in item["text"])
        return {"text": f"{quote[:-1]} [{excerpt['id']}].", "coverage": "completa"}

    monkeypatch.setattr(judgment, "translated_query", translate)
    monkeypatch.setattr(chat_answers, "call", answer)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_htmlbox(pymupdf.Rect(50, 50, 550, 200), quote)
        content = pdf.tobytes()
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        project = client.post("/projects", json={"name": "Cross-language test"}).json()["id"]
        try:
            path = "/projects/" + project
            document = client.post(path + "/documents", files={"files": ("artigo.pdf", content, "application/pdf")}
                                   ).json()["documents"][0]["id"]
            assert process_once()
            assert client.patch(path, json={"consent": True}).is_success
            with db.db() as conn:
                conn.execute("UPDATE documents SET metadata=json_set(metadata,'$.language','pt') WHERE id=?", (document,))
            events = [json.loads(line[6:]) for line in client.post(path + "/chat", json={"question": question}).text.splitlines()
                      if line.startswith("data: ")]
            evidence = next(event["evidence"] for event in events if event["type"] == "answer")
            assert translations == ["pt"]
            assert [(item["document"], item["page"]) for item in evidence] == [(document, 1)]
        finally:
            client.delete("/projects/" + project, headers={"X-Thesys-Confirm-Token": token}).raise_for_status()
            retrieval.vector_client.cache_clear()

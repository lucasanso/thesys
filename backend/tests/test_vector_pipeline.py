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
    quote = "A vegetacao arborea sequestra dioxido de carbono por fotossintese."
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

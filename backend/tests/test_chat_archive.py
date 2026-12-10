import io
import json
import sqlite3
import time
from types import SimpleNamespace
from zipfile import ZipFile

import pymupdf
from fastapi.testclient import TestClient

from thesys import api, db, llm, worker
from thesys.chat_sources import clean_chat_archives
from thesys.llm import save_response

AUTH = {"Authorization": "Bearer chat-archive-test-alice-012345"}
OTHER = {"Authorization": "Bearer chat-archive-test-bob-098765"}
SESSION_HEADER = api.CHAT_SESSION_HEADER


def configure(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", db.dump({"alice": AUTH["Authorization"][7:], "bob": OTHER["Authorization"][7:]}))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)


def docx(text):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", f"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                         <w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>""")
    return output.getvalue()


def test_sources_and_history_stay_in_their_session_and_expire(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    cleared = []
    monkeypatch.setattr("thesys.chat_sources.clear_vectors", lambda project, document: cleared.append((project, document)))
    word_text = "A fonte exclusiva Cedrom registra um total de 432 unidades."
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((48, 72), "A fonte PDF registra o fator Miragem igual a sete.")
        pdf_bytes = pdf.tobytes()
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Pesquisa"}).json()["id"]
        path = f"/projects/{project}/chat"
        active = client.get(path).headers[SESSION_HEADER]
        headers = {SESSION_HEADER: active}
        upload = client.post(path + "/sources/files", headers=headers, files=[
            ("files", ("fonte.pdf", pdf_bytes, "application/pdf")),
            ("files", ("fonte.docx", docx(word_text), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
        ])
        assert upload.status_code == 202
        note = {"name": "Trecho", "text": "Uma nota privada sobre o tratamento estatístico de Cedrom."}
        pasted = client.post(path + "/sources/text", headers=headers, json=note)
        assert pasted.status_code == 202
        assert client.get(f"/projects/{project}/documents").json() == []
        assert client.post(path, headers=headers, json={"question": "Cedrom"}).status_code == 409
        for _ in range(3):
            assert worker.process_once()
        sources = client.get(path + "/sources", headers=headers).json()
        assert {row["format"] for row in sources if row["status"] == "ready"} == {"pdf", "txt", "docx"}
        text_id = pasted.json()["id"]
        word_id = next(source["id"] for source in sources if source["format"] == "docx")
        submit_headers = {**headers, "Accept": "application/json", "Prefer": "respond-async", "Idempotency-Key": "retry-502"}
        queued = client.post(path, headers=submit_headers, json={"question": "Cedrom"})
        assert queued.status_code == 202
        job = queued.json()["job"]
        assert {row["format"] for row in client.get(path + "/sources", headers=headers).json()} == {"pdf", "docx"}
        assert client.post(path, headers=submit_headers, json={"question": "Cedrom"}).json()["job"] == job
        assert client.post(path, headers=submit_headers, json={"question": "Pergunta diferente"}).status_code == 409
        detail_job = path + "/jobs/" + job
        assert client.get(detail_job).json()["status"] == "queued"
        assert client.get(detail_job, headers=OTHER).status_code == 404
        assert worker.process_once()
        processed = client.get(detail_job).json()
        assert processed["status"] == "completed"
        grounded = processed["response"]
        assert any(word_text == quote["quote"] and quote["format"] == "docx" for quote in grounded["evidence"])
        assert any(quote["document"] == text_id for quote in grounded["evidence"])
        assert client.get(f"/documents/{text_id}/pages/1").json()["text"] == note["text"]
        with db.db() as conn:
            conn.execute("ALTER TABLE documents DROP COLUMN chat_consumed")
        db.initialize()
        assert {row["format"] for row in client.get(path + "/sources", headers=headers).json()} == {"pdf", "docx"}
        second = client.post(path, headers={**headers, "Accept": "application/json"}, json={"question": "Cedrom"}).json()
        assert {quote["document"] for quote in second["evidence"]} == {word_id}
        reused = client.post(path + "/sources/text", headers=headers, json=note).json()
        assert reused["id"] == text_id and not reused.get("duplicate")
        assert client.post(path, headers=submit_headers, json={"question": "Cedrom"}).json()["job"] == job
        db.initialize()
        assert any(row["id"] == text_id for row in client.get(path + "/sources", headers=headers).json())
        third = client.post(path, headers={**headers, "Accept": "application/json"}, json={"question": "Cedrom"}).json()
        assert any(quote["document"] == text_id for quote in third["evidence"])
        assert {row["format"] for row in client.get(path + "/sources", headers=headers).json()} == {"pdf", "docx"}
        assert client.get(f"/documents/{word_id}/pages/1").json()["text"] == word_text
        assert client.patch(f"/projects/{project}", json={"consent": True}).is_success
        save_response(project, "chat-cache", {"text": "Resposta privada", "evidence": []}, session=active)

        new = client.post(path + "/archive", headers=headers).json()["session"]
        assert new != active
        assert client.post(path + "/archive", headers=headers).status_code == 409
        assert client.post(path, headers=headers, json={"question": "Cedrom"}).status_code == 409
        assert client.get(path).headers[SESSION_HEADER] == new
        assert client.get(path + "/sources").json() == []
        assert client.get(path).json() == []
        unrelated = client.post(path, headers={SESSION_HEADER: new, "Accept": "application/json"}, json={"question": "Cedrom"}).json()
        assert not unrelated["evidence"] and "Evidência insuficiente" in unrelated["text"]
        summaries = client.get(path + "/archive").json()
        assert len(summaries) == 1 and summaries[0]["title"] == "Cedrom"
        detail = path + "/archive/" + active
        archive = client.get(detail).json()
        assert [turn["response"] for turn in archive["messages"]] == [grounded, second, third]
        assert {row["format"] for row in archive["sources"]} == {"pdf", "docx"}
        assert client.get(detail, headers=OTHER).status_code == 404
        assert client.get(f"/documents/{word_id}/pages/1", headers=OTHER).status_code == 404

        with db.db() as conn:
            conn.execute("UPDATE chat_sessions SET archived_at=datetime('now','-30 days','+1 minute') WHERE id=?", (active,))
        clean_chat_archives()
        assert client.get(detail).status_code == 200
        with db.db() as conn:
            conn.execute("UPDATE chat_sessions SET archived_at=datetime('now','-30 days') WHERE id=?", (active,))
        assert client.get(detail).status_code == 404
        assert client.get(detail_job).status_code == 404
        assert client.get(f"/documents/{word_id}/pages/1").status_code == 404
        clean_chat_archives()
        assert client.get(path + "/archive").json() == []
        with db.db() as conn:
            assert not conn.execute("SELECT 1 FROM chat WHERE session=?", (active,)).fetchone()
            assert not conn.execute("SELECT 1 FROM cache WHERE key='chat-cache'").fetchone()
            assert not conn.execute("SELECT 1 FROM chat_jobs WHERE id=?", (job,)).fetchone()
            assert not conn.execute("SELECT 1 FROM lexical WHERE project=?", (project,)).fetchone()
            assert not conn.execute("SELECT 1 FROM expired_chat_sources").fetchone()
        assert set(cleared) == {(project, row["id"]) for row in sources}
        assert all(not db.original(project, row["id"], row["format"]).exists() for row in sources)


def test_chat_limits_messages_and_pasted_sources(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Pesquisa"}).json()["id"]
        path = f"/projects/{project}/chat"
        source = {"name": "Trecho", "text": "í" * 3000}
        assert client.post(path, json={"question": "á" * 3001}).status_code == 422
        assert client.post(path, json={"question": "á" * 3000}).is_success
        assert client.post(path + "/sources/text", json={**source, "text": source["text"] + "x"}).status_code == 422
        assert client.post(path + "/sources/text", json=source).status_code == 202
        assert worker.process_once()
        assert client.get(path).json()[0]["question"] == "á" * 3000


def test_chat_tools_and_skills_use_short_literal_sources_and_reuse_validated_answers(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    for name, value in {"LLM_MODEL": "fixture", "LLM_BASE_URL": "https://example.test/v1", "LLM_API_KEY": "local-fixture",
                        "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(name, value)
    calls = []
    relevant = "Cedrom melhorou a medida observada em 7% durante o ensaio."
    source = ("Dados preliminares e observações adicionais da equipe. " * 36) + relevant

    def complete(**request):
        payload = json.loads(request["messages"][1]["content"])
        calls.append(payload["action"])
        assert request["max_completion_tokens"] <= 2000
        assert len(payload["excerpts"]) <= 4 and all(len(row["text"]) <= 1200 for row in payload["excerpts"])
        row = next(row for row in payload["excerpts"] if relevant in row["text"])
        result = {"text": "Os trechos disponíveis descrevem a melhora de 7%.",
                  "evidence": [{"chunk_id": row["chunk_id"], "quote": relevant}]}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=190, completion_tokens=45),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: sdk)
    with TestClient(api.app, headers={**AUTH, "Accept": "application/json"}) as client:
        project = client.post("/projects", json={"name": "Ferramentas do chat"}).json()["id"]
        project_path = f"/projects/{project}"
        path = project_path + "/chat"
        uploaded = client.post(path + "/sources/files", files=[
            ("files", ("Cedrom.docx", docx(source), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
            ("files", ("Outro.docx", docx("O ensaio controlado Cedrom observou variação nas medições."),
                       "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
        ])
        assert uploaded.status_code == 202 and worker.process_once() and worker.process_once()
        assert client.patch(project_path, json={"consent": True}).is_success
        passages = client.post(path, json={"question": "Cedrom", "action": "passages"}).json()
        assert len(passages["documents"]) == 2 and any(relevant in row["quote"] for row in passages["evidence"])
        references = client.post(path, json={"question": "Cedrom.docx", "action": "references"}).json()
        assert references["documents"][0]["name"] == "Cedrom.docx" and not references["evidence"]
        assert not calls

        synthesis = {"question": "Cedrom", "action": "synthesis"}
        result = client.post(path, json=synthesis).json()
        match, = result["evidence"]
        assert match["quote"] == relevant and source[match["start"]:match["end"]] == relevant
        assert client.post(path, json=synthesis).json() == result and calls == ["synthesis"]
        headers = {"Prefer": "respond-async", "Idempotency-Key": "compare-cedrom"}
        queued = client.post(path, headers=headers, json={**synthesis, "action": "compare"})
        assert queued.status_code == 202 and worker.process_once()
        assert client.post(path, headers=headers, json=synthesis).status_code == 409
        done = client.get(path + "/jobs/" + queued.json()["job"]).json()
        assert done["status"] == "completed" and done["response"]["evidence"][0]["quote"] == relevant
        assert calls == ["synthesis", "compare"]
        assert client.get(path, headers=OTHER).status_code == 404


def test_legacy_chat_history_migrates_once_and_expires_while_idle(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(api, "CHAT_PURGE_INTERVAL", 0.05)
    with sqlite3.connect(tmp_path / "thesys.sqlite") as conn:
        conn.executescript("""
            CREATE TABLE projects (id TEXT PRIMARY KEY, owner TEXT, name TEXT, consent INTEGER, created TEXT);
            INSERT INTO projects VALUES ('legacy','alice','Legado',0,CURRENT_TIMESTAMP);
            CREATE TABLE chat (id INTEGER PRIMARY KEY, project TEXT, question TEXT, response TEXT, created TEXT);
            INSERT INTO chat VALUES (1,'legacy','Pergunta antiga','{"text":"Resposta","evidence":[]}',CURRENT_TIMESTAMP);
            CREATE TABLE cache (key TEXT PRIMARY KEY, project TEXT, payload TEXT);
            INSERT INTO cache VALUES ('old-chat','legacy','{"text":"Resposta","evidence":[]}');
            INSERT INTO cache VALUES ('audit','legacy','{"verdict":"sustentada","evidence":[]}');
        """)
    with TestClient(api.app, headers=AUTH) as client:
        path = "/projects/legacy/chat"
        response = client.get(path)
        session = response.headers[SESSION_HEADER]
        assert response.json()[0]["question"] == "Pergunta antiga"
        db.initialize()
        assert client.get(path).headers[SESSION_HEADER] == session
        assert client.post(path + "/archive", headers={SESSION_HEADER: session}).status_code == 201
        with db.db() as conn:
            assert conn.execute("SELECT key FROM cache").fetchone()[0] == "audit"
            conn.execute("UPDATE chat_sessions SET archived_at=datetime('now','-31 days') WHERE id=?", (session,))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with db.db() as conn:
                if not conn.execute("SELECT 1 FROM chat_sessions WHERE id=?", (session,)).fetchone():
                    break
            time.sleep(0.03)
        else:
            raise AssertionError("O expurgo em segundo plano não removeu a sessão.")

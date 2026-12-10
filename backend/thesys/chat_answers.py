"""Ground chat answers in the available corpus and save them to their original session."""
import json

from .audit import Quote, literal_evidence
from .db import CHAT_RETENTION, db, dump
from .llm import PROMPT_VERSION, STRING, Paused, array, cached_response, call, model, object_schema, save_response
from .retrieval import retrieve


def answer_chat(project, session, question, language, documents, consent, run):
    insufficient = "Evidência insuficiente nas fontes disponíveis. Adicione uma fonte ou refine a pergunta."
    response = {"text": insufficient, "evidence": []}
    local_evidence = []
    try:
        rows = [row for row in retrieve(project, question, documents, limit=5, allow_lexical_fallback=True)
                if not row["review"] and len(row["text"]) >= 15]
        local_evidence = literal_evidence([
            Quote(chunk_id=row["id"], quote=row["text"][:350]) for row in rows
        ], rows) or []
        if rows and consent and model():
            response = {"text": insufficient, "evidence": local_evidence}
            aliases = {str(i): {**row, "text": row["text"][:1900]} for i, row in enumerate(rows, 1)}
            sent = [{"chunk_id": alias, "text": row["text"]} for alias, row in aliases.items()]
            schema = object_schema(text=STRING, evidence=array(object_schema(
                chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING
            )))
            payload = {"question": question, "language": language, "excerpts": sent}
            key, cached = cached_response(project, "chat", PROMPT_VERSION, [payload, aliases], session=session)
            for _ in range(2):
                raw = cached if cached is not None else call(
                           project, run, "chat", "Responda no idioma solicitado. Justifique cada afirmação "
                           "relevante com uma citação literal da fonte recuperada. Se os trechos não sustentarem "
                           "a resposta, declare evidência insuficiente e retorne a lista evidence vazia. "
                           "Não calcule indicadores globais.", payload, schema)
                if not isinstance(raw, dict) or not isinstance(raw.get("text"), str) or not raw["text"].strip():
                    continue
                try:
                    quotes = [Quote.model_validate(item) for item in raw.get("evidence", [])]
                except (ValueError, TypeError):
                    continue
                if not quotes:
                    break
                evidence = literal_evidence([
                    Quote(chunk_id=aliases.get(quote.chunk_id, {}).get("id", ""), quote=quote.quote) for quote in quotes
                ], list(aliases.values()))
                if evidence:
                    response = {"text": raw["text"], "evidence": evidence}
                    if cached is None:
                        save_response(project, key, raw, session=session)
                    break
        elif rows:
            response = {"text": "Encontrei trechos para conferência. A avaliação com IA requer consentimento e modelo configurado.",
                        "evidence": local_evidence}
    except Paused as reason:
        response = {"text": str(reason), "evidence": local_evidence}
    except Exception:
        response["text"] = "A recuperação está indisponível. Tente novamente após verificar os serviços."
    return response


def record_chat(conn, project, session, question, response):
    row = conn.execute("""INSERT INTO chat(project,session,question,response)
                         SELECT ?,?,?,? FROM chat_sessions s
                         WHERE s.id=? AND s.project=?
                         AND (s.archived_at IS NULL OR s.archived_at > datetime('now', ?))
                         RETURNING id""", (project, session, question, dump(response), session, project, CHAT_RETENTION)).fetchone()
    return row[0] if row else None


def process_chat_job(job):
    payload = json.loads(job["payload"])
    with db() as conn:
        project = conn.execute("""SELECT p.consent FROM projects p JOIN chat_sessions s ON s.project=p.id
                                  WHERE p.id=? AND s.id=? AND (s.archived_at IS NULL OR s.archived_at > datetime('now', ?))""",
                               (job["project"], job["session"], CHAT_RETENTION)).fetchone()
    if project is None:
        return
    response = answer_chat(job["project"], job["session"], payload["question"], payload["language"],
                           payload["documents"], bool(project["consent"]), job["id"])
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM chat_jobs WHERE id=? AND status='running'", (job["id"],)).fetchone():
            return
        turn = record_chat(conn, job["project"], job["session"], payload["question"], response)
        if turn is not None:
            conn.execute("UPDATE chat_jobs SET status='completed',turn=? WHERE id=?", (turn, job["id"]))

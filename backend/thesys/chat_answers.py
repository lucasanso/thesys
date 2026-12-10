"""Ground chat answers in the available corpus and save them to their original session."""
import json

from .audit import CLASSES, Quote, literal_evidence
from .confidence import estimate_confidence
from .db import CHAT_RETENTION, db, dump
from .literal_overlap import document_matches
from .llm import PROMPT_VERSION, STRING, Paused, array, cached_response, call, model, object_schema, save_response
from .retrieval import retrieve


ANALYSIS_CLASSES = tuple(verdict for verdict in CLASSES if verdict != "não sustentada")


def answer_chat(project, session, question, language, documents, consent, run, *, mode="question"):
    analyzing = mode == "analysis"
    verdict = "indeterminada"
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
            properties = dict(text=STRING, evidence=array(object_schema(
                chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING
            )))
            instruction = ("Responda no idioma solicitado. Justifique cada afirmação relevante com uma citação literal "
                           "da fonte recuperada. Se os trechos não sustentarem a resposta, declare evidência insuficiente "
                           "e retorne a lista evidence vazia. Não calcule indicadores globais.")
            purpose = "chat"
            if analyzing:
                purpose = "chat_analysis"
                properties["verdict"] = {"type": "string", "enum": list(ANALYSIS_CLASSES)}
                instruction = ("Classifique uma afirmação verificável comparando-a com os trechos das fontes. Use "
                               "sustentada quando a evidência confirmar a afirmação, parcial quando confirmar apenas "
                               "uma parte e contraditória quando a fonte indicar algo explicitamente incompatível nas "
                               "mesmas condições. Use indeterminada quando faltar evidência ou uma afirmação bem "
                               "definida. Escreva em text uma justificativa curta que relacione a afirmação à evidência, "
                               "no idioma solicitado. Copie citações literais das fontes que sustentem o julgamento. "
                               "Retorne evidence vazio para indeterminada. Não estime percentuais.")
            schema = object_schema(**properties)
            payload = {"question": question, "language": language, "excerpts": sent}
            key, cached = cached_response(project, purpose, PROMPT_VERSION, [payload, aliases], session=session)
            for _ in range(2):
                raw = cached if cached is not None else call(project, run, purpose, instruction, payload, schema)
                if not isinstance(raw, dict) or not isinstance(raw.get("text"), str) or not raw["text"].strip():
                    continue
                proposed = raw.get("verdict") if analyzing else None
                if analyzing and proposed not in ANALYSIS_CLASSES:
                    continue
                try:
                    quotes = [Quote.model_validate(item) for item in raw.get("evidence", [])]
                except (ValueError, TypeError):
                    continue
                if analyzing and proposed == "indeterminada":
                    break
                if not quotes:
                    if analyzing:
                        continue
                    break
                evidence = literal_evidence([
                    Quote(chunk_id=aliases.get(quote.chunk_id, {}).get("id", ""), quote=quote.quote) for quote in quotes
                ], list(aliases.values()))
                if evidence:
                    response = {"text": raw["text"], "evidence": evidence}
                    if analyzing:
                        verdict = proposed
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
    if analyzing:
        response["analysis"] = {"verdict": verdict, "confidence": estimate_confidence(verdict, response["evidence"])}
        response["analysis"]["literal_overlap"] = document_matches(project, question, documents)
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
                           payload["documents"], bool(project["consent"]), job["id"], mode=payload.get("mode", "question"))
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM chat_jobs WHERE id=? AND status='running'", (job["id"],)).fetchone():
            return
        turn = record_chat(conn, job["project"], job["session"], payload["question"], response)
        if turn is not None:
            conn.execute("UPDATE chat_jobs SET status='completed',turn=? WHERE id=?", (turn, job["id"]))

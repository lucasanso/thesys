"""Ground chat answers in the available corpus and save them to their original session."""
import json

from .audit import CLASSES, Quote, literal_evidence
from .confidence import estimate_confidence
from .db import CHAT_RETENTION, db, dump
from .literal_overlap import document_matches
from .llm import STRING, Paused, array, cached_response, call, model, object_schema, save_response
from .retrieval import retrieve


ANALYSIS_CLASSES = tuple(verdict for verdict in CLASSES if verdict != "não sustentada")
ANALYSIS_REVISION = "chat-analysis-2"
CHAT_REVISION = "chat-general-1"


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
        if consent and model() and (rows or not analyzing):
            response = {"text": insufficient, "evidence": local_evidence}
            aliases = {str(i): {**row, "text": row["text"][:1900]} for i, row in enumerate(rows, 1)}
            sent = [{"chunk_id": alias, "text": row["text"]} for alias, row in aliases.items()]
            evidence_schema = array(object_schema(chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING))
            properties = dict(text=STRING, evidence=evidence_schema) if aliases else dict(text=STRING)
            instruction = ("Atenda perguntas gerais, explique conceitos e ajude a criar, revisar ou sugerir textos no idioma solicitado. "
                           "Para afirmações sobre documentos específicos, use somente excerpts e inclua citações literais. "
                           "Se faltar base documental para a pergunta, diga quais informações faltam. Para sugestões, rascunhos "
                           "ou explicações gerais que não dependem dos artigos, responda normalmente e use evidence vazio. "
                           "Não invente citações, referências ou resultados de pesquisa.")
            purpose = "chat"
            revision = CHAT_REVISION
            if analyzing:
                purpose = "chat_analysis"
                revision = ANALYSIS_REVISION
                properties = dict(verdict={"type": "string", "enum": list(ANALYSIS_CLASSES)},
                                  evidence={**evidence_schema, "minItems": 1, "maxItems": 3},
                                  text={"type": "string", "minLength": 24})
                instruction = ("Compare a afirmação em question com excerpts. Escolha em verdict: sustentada se a fonte "
                               "confirmar, parcial se confirmar só em parte, contraditória se indicar algo incompatível "
                               "nas mesmas condições, ou indeterminada se faltar evidência ou uma afirmação bem definida. "
                               "Em evidence, copie pelo menos uma frase inteira dos trechos e inclua o chunk_id dela. "
                               "Para indeterminada, cite o trecho mais pertinente. Em text, explique numa frase por que "
                               "a citação leva à classificação e compare os valores relevantes, no idioma solicitado. "
                               "Não repita só a classificação e não estime percentuais de confiança.")
            schema = object_schema(**properties)
            payload = {"question": question, "language": language, "excerpts": sent}
            key, cached = cached_response(project, purpose, revision, [payload, aliases], session=session)
            for attempt in range(2):
                retry = ""
                if analyzing and attempt:
                    retry = " Copie a frase do início ao ponto final, exatamente como aparece na fonte, incluindo os números."
                raw = cached if cached is not None else call(project, run, purpose, instruction + retry, payload, schema)
                if not isinstance(raw, dict) or not isinstance(raw.get("text"), str) or not raw["text"].strip():
                    continue
                proposed = raw.get("verdict") if analyzing else None
                if analyzing and (proposed not in ANALYSIS_CLASSES or len(raw["text"].strip()) < 24):
                    continue
                try:
                    quotes = [Quote.model_validate(item) for item in raw.get("evidence", [])]
                except (ValueError, TypeError):
                    continue
                if not quotes:
                    if analyzing:
                        continue
                    response = {"text": raw["text"], "evidence": []}
                    if cached is None:
                        save_response(project, key, raw, session=session)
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
    else:
        found = {}
        for source in local_evidence:
            found.setdefault(source["document"], source)
        response["documents"] = list(found.values())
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

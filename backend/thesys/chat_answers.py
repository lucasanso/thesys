"""Ground chat answers in the available corpus and save them to their original session."""
import json
import re
from typing import Literal

from .audit import CLASSES, Quote, literal_evidence, normalize
from .confidence import estimate_confidence
from .db import CHAT_RETENTION, db, dump
from .literal_overlap import document_matches
from .llm import STRING, Paused, array, cached_response, call, model, object_schema, save_response
from .retrieval import retrieve, tokenize


ANALYSIS_CLASSES = tuple(verdict for verdict in CLASSES if verdict != "não sustentada")
ANALYSIS_REVISION = "chat-analysis-2"
CHAT_REVISION = "chat-general-2"
ChatAction = Literal["passages", "references", "synthesis", "compare"]
SKILLS = {
    "synthesis": "Sintetize os achados relevantes e diferencie resultados, limitações e lacunas do conjunto de fontes.",
    "compare": "Compare as fontes sobre a pergunta. Separe convergências de divergências e considere a população e o método.",
}


def chat_excerpt(row, terms, size):
    text = row["text"]
    start = 0
    if len(text) > size and terms:
        matches = [match.start() for match in re.finditer(r"\w{3,}", text) if normalize(match[0]) in terms]
        if matches:
            center = max(matches, key=lambda point: sum(abs(point - other) <= size // 3 for other in matches))
            start = min(max(0, center - size // 3), len(text) - size)
            boundary = text.find(" ", start, start + 40) if start else -1
            if boundary >= 0:
                start = boundary + 1
    return {**row, "text": text[start:start + size], "start": row["start"] + start}


def references_answer(project, documents, question, found, insufficient):
    with db() as conn:
        candidates = conn.execute("""SELECT id,name,format,metadata FROM documents WHERE project=? AND status='ready'
                                     AND id IN (SELECT value FROM json_each(?))""", (project, dump(documents))).fetchall()
    query = normalize(question)
    records = {row["id"]: (row, json.loads(row["metadata"])) for row in candidates}
    selected = {key: {"document": key, "name": meta.get("title") or row["name"], "format": row["format"], "page": 1}
                for key, (row, meta) in records.items()
                if any(value and query in normalize(value) for value in (row["name"], meta.get("title"), meta.get("doi")))}
    for key, source in found.items():
        if key in records and key not in selected:
            selected[key] = source
    sources = list(selected.values())[:5]
    references = []
    for source in sources:
        row, meta = records[source["document"]]
        fields = [str(value) for value in (meta.get("authors"), meta.get("year"), meta.get("title") or row["name"],
                                          f"DOI {meta['doi']}" if meta.get("doi") else None) if value]
        references.append(" · ".join(fields))
    return {"text": "\n".join(references) or insufficient, "evidence": [], "documents": sources}


def answer_chat(project, session, question, language, documents, consent, run, *, mode="question", action=None):
    analyzing = mode == "analysis"
    skill = SKILLS.get(action)
    verdict = "indeterminada"
    insufficient = "Evidência insuficiente nas fontes disponíveis. Adicione uma fonte ou refine a pergunta."
    response = {"text": insufficient, "evidence": []}
    local_evidence = []
    try:
        rows = [row for row in retrieve(project, question, documents, limit=8 if action == "compare" else 5,
                                        allow_lexical_fallback=True)
                if not row["review"] and len(row["text"]) >= 15]
        terms = set(tokenize(normalize(question)))
        snippets = [chat_excerpt(row, terms, 350) for row in rows[:5]]
        local_evidence = literal_evidence([
            Quote(chunk_id=row["id"], quote=row["text"]) for row in snippets
        ], snippets) or []
        found = {}
        for source in local_evidence:
            found.setdefault(source["document"], source)
        if action == "passages":
            return {"text": "Trechos encontrados nas fontes do projeto e da conversa." if found else insufficient,
                    "evidence": local_evidence, "documents": list(found.values())}
        if action == "references":
            return references_answer(project, documents, question, found, insufficient)
        if action == "compare" and len({row["document"] for row in rows}) < 2:
            return {"text": "A comparação precisa de trechos de duas fontes. Adicione outra fonte ou refine a pergunta.",
                    "evidence": local_evidence, "documents": list(found.values())}
        if consent and model() and (rows or not (analyzing or skill)):
            response = {"text": insufficient, "evidence": local_evidence}
            if action == "compare" and rows:
                other = next((row for row in rows[1:] if row["document"] != rows[0]["document"]), None)
                if other:
                    rows = [rows[0], other, *(row for row in rows[1:] if row["id"] != other["id"])]
            selected = []
            seen = set()
            for row in rows:
                excerpt = {**row, "text": row["text"][:1900]} if analyzing else chat_excerpt(row, terms, 1200)
                signature = (row["document"], " ".join(excerpt["text"].split()))
                if signature in seen:
                    continue
                selected.append(excerpt)
                seen.add(signature)
                if len(selected) == (5 if analyzing else 4):
                    break
            aliases = {str(i): row for i, row in enumerate(selected, 1)}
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
            if skill:
                properties["evidence"] = {**evidence_schema, "minItems": 1, "maxItems": 3}
                instruction = (skill + " Use somente excerpts e cite cada achado com até três trechos literais. "
                               "Explique quando as fontes não permitem a conclusão, no idioma solicitado.")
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
            if skill:
                payload["action"] = action
            key, cached = cached_response(project, purpose, revision, [payload, aliases], session=session)
            for attempt in range(2):
                retry = " Confira o chunk_id e copie a frase da fonte sem alterar palavras ou números." if attempt else ""
                raw = cached if cached is not None and not attempt else call(
                    project, run, purpose, instruction + retry, payload, schema,
                    max_output=None if analyzing else 2000 if skill else 1600,
                )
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
                    if analyzing or skill:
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
                           payload["documents"], bool(project["consent"]), job["id"], mode=payload.get("mode", "question"),
                           action=payload.get("action"))
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM chat_jobs WHERE id=? AND status='running'", (job["id"],)).fetchone():
            return
        turn = record_chat(conn, job["project"], job["session"], payload["question"], response)
        if turn is not None:
            conn.execute("UPDATE chat_jobs SET status='completed',turn=? WHERE id=?", (turn, job["id"]))

import json
import logging
import math
import os
import re
import time
from functools import wraps

from pydantic import ValidationError

from .citations import (article_years, bibliography_author, bibliography_catalog, citation_diagnostic, institutions_in,
                        mentioned_sources, matches_author, references, resolve_sources, YEAR)
from .comparison import compare_batch
from .confidence import estimate_confidence
from .findings import indeterminate
from .evidence import JUDGE_CLASSES, NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence
from .llm import (BOOLEAN, STRING, ContextFailure, InvalidJSON, Refused, TechnicalFailure, Truncated, array, cached_response,
                  call, inference_identity, object_schema, save_response)
from .execution import CLAIM, claim_profile, step
from . import nli
from .risk import flag as flag_risk
from .db import db, dump
from .language import identify_language
from .numbers import compare as compare_numbers, quantities
from .retrieval import take_stats
from .telemetry import measure, timed as time_stage
from .retrieval import document_chunks, passage_windows, query_embedding_scope, retrieve, search_terms

CRITICAL = {"contraditória", "não sustentada"}
CONCLUSIVE = {"sustentada", "parcial", *CRITICAL}
# Why a finding stayed indeterminate; the report groups indeterminate findings by these codes.
REASONS = {
    "referencia_ambigua": "Referência ambígua",
    "sem_trechos_recuperados": "Busca sem trechos da fonte",
    "evidencia_insuficiente": "Trechos recuperados não tratam da afirmação",
    "avaliacao_invalida": "Resposta do modelo sem evidência verificável",
    "divergencia_critica": "Alerta crítico sem confirmação",
    "localizacao_nao_confirmada": "Afirmação não localizada no trecho",
    "sem_afirmacao": "Trecho sem afirmação verificável",
    "biblioteca_vazia": "Biblioteca sem artigos",
    "outro": "Outros motivos",
}


def researcher_examples(project, limit=4):
    """The researcher's own corrections, used as examples so the judgment follows their criteria."""
    try:
        with db() as conn:
            rows = conn.execute("""
                SELECT r.payload, r.review FROM results r JOIN audits a ON a.id=r.audit
                WHERE a.project=? AND r.review IS NOT NULL ORDER BY a.rowid DESC, r.rowid DESC LIMIT 200
            """, (project,)).fetchall()
    except Exception:
        return []
    return select_examples(rows, limit)


def select_examples(rows, limit=4):
    corrected, confirmed = [], []
    for payload, review in rows:
        prediction, review = json.loads(payload), json.loads(review)
        quote = next((item.get("quote") for item in [review.get("evidence") or {}, *prediction.get("evidence", [])]
                      if item.get("quote")), "")
        if not quote or review.get("verdict") not in JUDGE_CLASSES:
            continue
        example = {"claim": prediction.get("claim", ""), "evidence": quote[:400], "verdict": review["verdict"],
                   "researcher_note": (review.get("note") or "")[:300]}
        (corrected if review["verdict"] != prediction.get("verdict") else confirmed).append(example)
    # Corrections teach the most; one confirmed case keeps the examples balanced.
    chosen = corrected[:limit - 1] + confirmed[:1] if confirmed else corrected[:limit]
    return chosen[:limit]


def judge(run, claim, rows, expanded, *, tiebreak=False, whole=False, compact=False):
    references = {str(index): row["id"] for index, row in enumerate(rows, 1)}
    hints = nli.read(claim["claim"], rows)
    payload = {"claim": claim["claim"], "thesis_sentence": claim["quote"], "citation": claim["citation"],
               "cited_evidence": [
                   {"chunk_id": str(index), "source": row["name"], "section": row["section"], "text": row["text"],
                    **({"inference_hint": {key: {"sentence": value["sentence"], "probability": value["score"]}
                                           for key, value in hints[row["id"]].items() if value}}
                       if row["id"] in hints else {})}
                   for index, row in enumerate(rows, 1)
               ], "expanded": expanded, **({"tiebreak": True} if tiebreak else {}),
               **({"whole_source": True} if whole else {}),
               **({"uncited": True} if claim.get("citation_status") == "sem citação" else {})}
    examples = [] if compact else researcher_examples(run["project"])
    if examples:
        payload["researcher_examples"] = examples
    cache_key, cached = cached_response(run["project"], "judgment", run["prompt"],
                                       [claim["citation"], run["corpus"], references, payload, "v4"])
    if cached is not None:
        return cached, None

    schema = object_schema(
        verdict={"type": "string", "enum": list(JUDGE_CLASSES)}, issue_types=array(STRING), rationale=STRING,
        evidence=array(object_schema(chunk_id={"type": "string", "enum": list(references)}, quote=STRING)),
        recommendation=STRING, needs_review=BOOLEAN, missing_information=array(STRING),
        parts=array(object_schema(part=STRING, verdict={"type": "string", "enum": list(JUDGE_CLASSES)})),
    )
    instruction = (
        "Você verifica se a fonte citada sustenta uma afirmação de uma tese. thesis_sentence é o trecho original da "
        "tese e claim é a afirmação extraída dele. Os trechos em cited_evidence vêm do artigo citado e podem estar "
        "em outro idioma, usar sinônimos, paráfrases ou termos técnicos equivalentes: avalie o sentido, não a "
        "coincidência de palavras. Use sustentada quando a fonte afirma o mesmo conteúdo, ainda que com outras "
        "palavras; parcial quando sustenta apenas parte, generaliza ou omite condições, população ou limitações; "
        "contraditória quando a mesma população e medida têm resultados explicitamente incompatíveis; não "
        "sustentada somente na busca ampliada, quando os trechos tratam do tema e não sustentam a afirmação; fora do "
        "escopo da fonte quando a fonte trata de outro assunto, população, medida ou condição, citando em evidence uma "
        "frase que mostre do que a fonte trata; indeterminada apenas quando os trechos não permitem concluir nada. "
        "Se a afirmação tiver mais de uma proposição (por exemplo, dois efeitos, duas populações ou um número e uma "
        "relação causal), liste cada uma em parts com sua própria classificação; para uma proposição só, deixe parts "
        "vazio. Para cada evidência, copie em quote uma ou mais frases exatas do campo text, sem traduzir, incluindo "
        "os acentos, e use o chunk_id desse trecho. Toda classificação diferente de indeterminada exige ao menos uma "
        "evidência. Justifique e sugira uma revisão em uma frase curta para cada campo."
    )
    if hints:
        instruction += (" inference_hint traz frases que um modelo local de inferência marcou como confirmando "
                        "(entails) ou contradizendo (contradicts) a afirmação: confira-as, mas decida pelo texto.")
    if examples:
        instruction += (" researcher_examples são classificações corrigidas pelo pesquisador deste projeto: siga o "
                        "mesmo critério em casos semelhantes.")
    if claim.get("citation_status") == "sem citação":
        instruction += (" A afirmação não tem citação: cited_evidence traz trechos dos artigos da biblioteca mais "
                        "próximos dela, não de uma fonte citada. Classifique pelo que esses artigos dizem; use fora do "
                        "escopo da fonte quando nenhum deles trata do assunto.")
    if whole:
        instruction += (" cited_evidence contém o(s) artigo(s) inteiro(s): se nenhum trecho sustenta a afirmação, não use "
                        "indeterminada por falta de busca.")
    if tiebreak:
        instruction += (" Duas leituras anteriores divergiram sobre um alerta crítico: leia todos os trechos com "
                        "atenção a população, medida e condições antes de decidir.")
    for attempt in range(2):
        try:
            raw = call(run["project"], run["id"], "judgment",
                       instruction + ("" if attempt == 0 else " Na tentativa anterior, as citações não foram "
                                      "encontradas literalmente: copie frases curtas exatamente como aparecem em text."),
                       payload, schema, page=claim["location"]["page"])
            result = Judgment.model_validate(raw)
        except ContextFailure:
            if compact or len(rows) < 2:
                raise
            return judge(run, claim, rows[:max(1, len(rows) // 2)], expanded, tiebreak=tiebreak, compact=True)
        except ValidationError:
            reason = "O modelo devolveu um julgamento fora do formato esperado."
            continue
        except (InvalidJSON, Refused, Truncated) as failure:
            reason = str(failure)
            continue
        if any(item.chunk_id not in references for item in result.evidence):
            reason = "O modelo indicou um identificador de fonte que não existe na busca."
            continue
        evidence = literal_evidence([
            Quote(chunk_id=references.get(quote.chunk_id, ""), quote=quote.quote) for quote in result.evidence
        ], rows)
        verdict = combine([part.verdict for part in result.parts]) or result.verdict
        if (verdict in JUDGE_CLASSES and evidence is not None
                and (evidence or verdict == "indeterminada")):
            answer = result.model_dump()
            answer["evidence"] = evidence
            if verdict != result.verdict:
                answer["model_verdict"] = result.verdict
            answer["verdict"] = verdict
            save_response(run["project"], cache_key, answer)
            return answer, None
        reason = "O modelo não forneceu uma passagem verificável da fonte."
    return None, reason


def combine(verdicts):
    """Derive the verdict of a compound claim from the verdicts of its propositions."""
    verdicts = [verdict for verdict in verdicts if verdict in JUDGE_CLASSES]
    if len(verdicts) < 2:
        return None
    found = set(verdicts)
    if len(found) == 1:
        return verdicts[0]
    if "contraditória" in found:
        return "contraditória"
    if found & {"sustentada", "parcial"}:
        return "parcial"
    for verdict in ("não sustentada", OUTSIDE_SCOPE):
        if verdict in found:
            return verdict
    return "indeterminada"


def reconcile(first, second):
    """Combine the initial and expanded judgments without discarding consistent evidence."""
    critical = CRITICAL
    if second is None or second["verdict"] == "indeterminada":
        if first and first["verdict"] not in critical | {"indeterminada"}:
            return first
        if first and first["verdict"] in critical:
            return None
        return second or first
    if second["verdict"] in critical:
        if first and first["verdict"] not in {second["verdict"], "indeterminada"}:
            return {**second, "disagreement": True}
        if not first or first["verdict"] == "indeterminada":
            return {**second, "needs_review": True}
        return second
    if first and first["verdict"] not in {second["verdict"], "indeterminada"}:
        return {**second, "needs_review": True}
    return second


def fit(rows, budget=16500, *, query=""):
    selected = []
    for row in rows:
        size = len(row["text"].encode()) + 240
        if size > budget:
            if not query or budget < 650:
                continue
            terms = set(search_terms(query))
            # UTF-8 offsets remain page-character offsets, including after cropping.
            windows = passage_windows(row, (budget - 240) // 2)
            eligible = (piece for piece in windows if len(piece["text"].encode()) <= budget - 240)
            row = max(eligible, key=lambda piece: len(terms.intersection(search_terms(piece["text"]))), default=None)
            if row is None:
                continue
            size = len(row["text"].encode()) + 240
        budget -= size
        selected.append(row)
    return selected


def merge(*groups):
    """Interleave ranked result lists without duplicates."""
    seen, merged = set(), []
    for rank in range(max(map(len, groups), default=0)):
        for group in groups:
            if rank < len(group) and group[rank]["id"] not in seen:
                seen.add(group[rank]["id"])
                merged.append(group[rank])
    return merged


def with_neighbors(rows, chunks, hits):
    """Follow each of the first hits with the chunks around it: results and numbers often sit a paragraph away."""
    position = {row["id"]: index for index, row in enumerate(chunks)}
    output, seen = [], set()
    for rank, row in enumerate(rows):
        group = [row]
        index = position.get(row["id"])
        if rank < hits and index is not None:
            group = [chunks[i] for i in (index - 1, index, index + 1)
                     if 0 <= i < len(chunks) and chunks[i]["document"] == row["document"]]
            group = [row if item["id"] == row["id"] else item for item in group]
        for item in group:
            if item["id"] not in seen:
                seen.add(item["id"])
                output.append(item)
    return output


def english_query(run, claim):
    """Translate the claim into English; kept as before so the cached translations stay valid."""
    payload = {"claim": claim["claim"]}
    key, cached = cached_response(run["project"], "query-en", "v1", payload)
    if cached is not None:
        return cached.get("query", "")
    try:
        raw = call(run["project"], run["id"], "query_translation",
                   "Traduza a afirmação para o inglês técnico usado em artigos científicos, preservando números, "
                   "unidades, populações e termos técnicos. Devolva só a tradução em query.",
                   payload, object_schema(query=STRING), page=(claim.get("location") or {}).get("page"))
    except (InvalidJSON, Refused, Truncated):
        return ""
    query = raw.get("query", "") if isinstance(raw, dict) else ""
    if isinstance(query, str) and query.strip():
        save_response(run["project"], key, {"query": query.strip()})
        return query.strip()
    return ""


def translated_query(run, claim, language):
    """Translate the claim into a language of the library; the original query is always searched too."""
    if language == "en":
        return english_query(run, claim)
    payload = {"claim": claim["claim"], "language": language}
    key, cached = cached_response(run["project"], f"query-{language}", "v1", payload)
    if cached is not None:
        return cached.get("query", "")
    try:
        raw = call(run["project"], run["id"], "query_translation",
                   "Traduza a afirmação para o idioma indicado em language (código ISO 639-1), no registro técnico "
                   "usado em artigos científicos, preservando números, unidades, populações e termos técnicos. "
                   "Devolva só a tradução em query.",
                   payload, object_schema(query=STRING), page=(claim.get("location") or {}).get("page"))
    except (InvalidJSON, Refused, Truncated):
        return ""
    query = raw.get("query", "") if isinstance(raw, dict) else ""
    if isinstance(query, str) and query.strip():
        save_response(run["project"], key, {"query": query.strip()})
        return query.strip()
    return ""


def library_languages(run, ids):
    """Languages of the articles being searched, as their metadata records them; no language is assumed."""
    found = {(item.get("metadata") or {}).get("language") for item in run["corpus"] if item["id"] in set(ids)}
    # "und" marks an article whose language was not detected: there is nothing to translate into.
    return sorted(language for language in found
                  if isinstance(language, str) and language != "und" and re.fullmatch(r"[a-z]{2,3}", language))


def queries(run, claim, query, ids):
    """The original query plus one translation for each other language present among the searched articles."""
    found = [query]
    own = identify_language(claim["claim"] + " " + claim["quote"])
    if own == "und":
        # Short claims are often undetectable; the language declared for the audited material decides then.
        own = (run.get("scope") or {}).get("language") or own
    for language in library_languages(run, ids):
        if language != own:
            translated = translated_query(run, claim, language)
            if translated and translated not in found:
                found.append(translated)
    return found


def judge_step(run, claim, rows, *, expanded=False, tiebreak=False, whole=False):
    stage = "desempate" if tiebreak else "segunda_leitura" if expanded else "primeira_leitura"
    identity = [inference_identity(), run.get("prompt"), run.get("index_identity"), claim["citation"],
                claim["claim"], claim["quote"], rows, whole]
    options = {"whole": whole, **({"tiebreak": True} if tiebreak else {})}
    return step(stage, identity, lambda: judge(run, claim, rows, expanded, **options),
                accept=lambda value: value[0] is not None)


def evaluate(run, claim, query, ids):
    """Judge a claim against the given sources; return (result, first judgment, failure reason and code)."""
    identity = [run.get("index_identity"), query, ids]
    chunks = step("evidencias_recuperadas", [identity, "documento"], lambda: document_chunks(run["project"], ids))
    whole = bool(chunks) and len(fit(chunks)) == len(chunks)
    searches = [query] if whole else queries(run, claim, query, ids)
    if whole:
        # The article fits in one request: the model reads all of it and retrieval cannot miss the passage.
        initial = chunks
    else:
        initial = step("evidencias_recuperadas", [identity, searches, "inicial"], lambda: fit(
            with_neighbors(merge(*(retrieve(run["project"], item, ids, 20, 7, allow_lexical_fallback=True) for item in searches))[:6], chunks, 3), query=query))
    if initial:
        first, reason = judge_step(run, claim, initial, whole=whole)
    else:
        first, reason = None, "A busca não encontrou trechos no artigo citado."
    code = "avaliacao_invalida" if initial else "sem_trechos_recuperados"
    ambiguous = (not first or first["verdict"] in CRITICAL | {OUTSIDE_SCOPE, "indeterminada"}
                 or any(e["review_required"] for e in first["evidence"]))
    if not ambiguous:
        return first, first, None
    if whole:
        expanded = chunks
    else:
        expanded = step("evidencias_recuperadas", [identity, searches, "ampliada"], lambda: fit(
            with_neighbors(merge(*(retrieve(run["project"], item, ids, 40, 15, allow_lexical_fallback=True) for item in searches)), chunks, 6), query=query))
    second, second_reason = judge_step(run, claim, expanded, expanded=True, whole=whole) if expanded else (None, reason)
    if expanded:
        code = "avaliacao_invalida" if second is None else code
    result = reconcile(first, second)
    if result is not None and result.get("disagreement"):
        # A third reading settles a critical alert; only an unresolved split stays indeterminate.
        third, _ = judge_step(run, claim, expanded, expanded=True, tiebreak=True, whole=whole)
        verdicts = {first["verdict"], second["verdict"]}
        if third and third["verdict"] in verdicts and third["verdict"] != "indeterminada":
            result = note({**third, "tiebreak": True}, "Classificação decidida por uma terceira leitura após divergência.")
        else:
            return None, first, ("Alerta crítico aguarda confirmação independente: as leituras divergiram.",
                                 "divergencia_critica")
    if result is not None:
        result = {**result, "second_reading": True}
    if result is None:
        return None, first, (second_reason or reason or "Evidência insuficiente nos trechos recuperados.", code)
    if result["verdict"] == "indeterminada":
        return None, first, (result["rationale"] or "Os trechos recuperados não tratam da afirmação.",
                             "evidencia_insuficiente")
    if result["verdict"] == "não sustentada" and len(expanded) < len(chunks):
        result = note(result, "A recuperação ampliada não cobriu todo o artigo; confira o restante da fonte.")
    return result, first, None


def chunk_text_pairs(ids):
    if not ids:
        return []
    try:
        with db() as conn:
            return [tuple(row) for row in conn.execute(
                "SELECT id, text FROM chunks WHERE id IN (SELECT value FROM json_each(?))", (dump(list(dict.fromkeys(ids))),))]
    except Exception:
        return []


def chunk_texts(ids):
    return [text for _, text in chunk_text_pairs(ids)]


def note(result, *messages):
    return {**result, "needs_review": True, "missing_information": [*result["missing_information"], *messages]}


def inference_threshold(name, default):
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if math.isfinite(value) else default


def score_candidates(query, rows):
    reranked = (bool(os.environ.get("RERANKER_MODEL")) and not any(row.get("retrieval_fallback") for row in rows)
                or any("rerank_score" in row for row in rows))
    minimum = inference_threshold("RAG_RERANK_MIN", .65) if reranked else inference_threshold("RAG_LEXICAL_MIN", .55)
    margin = max(0, inference_threshold("RAG_RERANK_MARGIN", .15) if reranked else inference_threshold("RAG_LEXICAL_MARGIN", .15))
    query_terms = set(search_terms(query))
    candidates = {}
    for row in rows:
        if reranked:
            score = row.get("rerank_score")
        else:
            overlap = query_terms.intersection(search_terms(row["text"]))
            score = len(overlap) / len(query_terms) if len(overlap) >= 2 else 0
        if score is not None and math.isfinite(score):
            document = row["document"]
            candidates[document] = max(candidates.get(document, -math.inf), score)
    ranked = sorted(candidates.items(), key=lambda pair: (-pair[1], pair[0]))
    best = ranked[0][1] if ranked else None
    gap = best - ranked[1][1] if len(ranked) > 1 else None
    supported = bool(best is not None and best >= minimum and (gap is None or gap > 0 and gap >= margin))
    # Articles above the relevance floor are read together when no single one stands out, so a claim that several
    # articles support is judged instead of being dropped for lack of margin. A reranker score of 0 is 50% relevance.
    floor = inference_threshold("RAG_RERANK_FLOOR", 0.0) if reranked else minimum
    limit = max(1, int(inference_threshold("RAG_UNCITED_CANDIDATES", 3)))
    candidates = [document for document, score in ranked if score >= floor][:limit]
    return (ranked[0][0] if supported else None), {"method": "reranker" if reranked else "sobreposição lexical",
            "score": best, "minimum": minimum, "margin": gap, "required_margin": margin,
            "floor": floor, "candidates": candidates}


def no_reference(claim, reason, rows=(), ranking=None):
    related = {}
    for row in rows:
        related.setdefault(row["document"], {key: row[key] for key in ("document", "name", "page", "format", "rerank_score") if key in row})
    return {**claim, "citation_status": "sem citação", "citation_origin": "sem_atribuicao",
            "citation_reason": reason, "verdict": NO_REFERENCE, "issue_types": ["sem atribuição"], "rationale": reason,
            "evidence": [], "needs_review": True, "missing_information": [reason],
            "recommendation": "Considere citar uma fonte que sustente a afirmação" +
                              (" e confira os artigos relacionados." if related else "."),
            "severity": "revisão", "assessment": "pendente", "citation_documents": [],
            "hallucination_risk": None, "hallucination_signals": [],
            "complementary": list(related.values())[:6], "confidence": estimate_confidence(NO_REFERENCE, []),
            **({"attribution_score": ranking} if ranking else {})}


def verify_uncited(run, claim):
    """Apply the same source selection and evidence budget in both audit modes."""
    if claim.get("extraction_review"):
        return indeterminate(claim, "O texto está marcado para revisão de extração.")
    corpus = run["corpus"]
    if not corpus:
        return no_reference(claim, "O trecho não tem uma fonte atribuída e a biblioteca não tem artigos disponíveis.")
    query = claim["claim"]
    mention = claim.get("citation_mention")
    matching = set(mentioned_sources(mention, corpus)) if mention else set()
    if mention:
        catalog = run.get("bibliography_entries")
        if catalog is None:
            catalog = bibliography_catalog(run.get("bibliography", ""), corpus)
        for entry in catalog:
            author = entry.get("author") or bibliography_author(entry["text"])
            if matches_author(mention, author):
                matching.update(entry.get("documents", ()))
    ids = sorted(matching) if matching else [article["id"] for article in corpus]
    searches = queries(run, claim, query, ids)
    found = {}
    for search in searches:
        # Most articles are in English: the translated query is what the lexical index and the reranker can match.
        for row in step("evidencias_recuperadas", [run.get("index_identity"), search, ids, "biblioteca"], lambda: retrieve(
                run["project"], search, ids, 60, 12, allow_lexical_fallback=True, passage_size=1400, unrestricted=True)):
            previous = found.get(row["id"])
            if previous is None or row.get("rerank_score", -math.inf) > previous.get("rerank_score", -math.inf):
                found[row["id"]] = row
    rows = sorted((row for row in found.values() if not row.get("review")),
                  key=lambda row: -row.get("rerank_score", -math.inf))
    selected, ranking = score_candidates(" ".join(searches), rows)
    if len(matching) == 1 and rows:
        selected = next(iter(matching))
    documents = [selected] if selected else list(ranking.get("candidates") or ())
    if not documents:
        reason = ("A menção corresponde a mais de um artigo e as passagens não distinguem uma fonte com segurança."
                  if len(matching) > 1 else
                  "A busca encontrou artigos próximos, mas nenhum com relevância suficiente para atribuir uma fonte."
                  if rows else "A busca não recuperou passagens adequadas para atribuir uma fonte.")
        return no_reference(claim, reason, rows, ranking)
    per_document = 6 if len(documents) == 1 else 3
    grouped = [[row for row in rows if row["document"] == document][:per_document] for document in documents]
    ordered = [row for rank in range(per_document) for group in grouped if rank < len(group) for row in [group[rank]]]
    passages = fit(ordered, budget=6800, query=query)
    result = step("primeira_leitura", [inference_identity(), run.get("prompt"), query, claim["quote"], passages, "biblioteca"],
                  lambda: compare_batch({**run, "current_page": claim.get("location", {}).get("page")}, query, passages,
                                        purpose="deep_analysis",
                                        target_excerpt=None if claim.get("extraction_status") == "trecho_original" else claim["quote"]),
                  accept=lambda value: value["verdict"] != "indeterminada") if passages else None
    if result and result.get("scope_match") == "parcial" and result["verdict"] == "sustentada":
        result = {**result, "verdict": "parcial"}
    verified = [item for item in result["evidence"] if item["document"] in documents and not item.get("review_required")] if result else []
    if not verified or result["verdict"] not in {"sustentada", "parcial"} or result.get("scope_match") not in {"direto", "parcial"}:
        return no_reference(claim, "Os artigos recuperados não permitem atribuir sustentação à afirmação.", rows, ranking)
    attributed = list(dict.fromkeys(item["document"] for item in verified))
    titles = {article["id"]: article["metadata"].get("title") or article.get("name") or article["id"]
              for article in corpus if article["id"] in attributed}
    title = "; ".join(titles.get(document, document) for document in attributed)
    reason = ("A menção foi associada a um artigo pela autoria ou bibliografia, com passagem verificável."
              if matching else "A busca identificou o artigo com pontuação suficiente e uma passagem verificável."
              if len(documents) == 1 else
              "Vários artigos tinham relevância próxima; a leitura conjunta encontrou passagem verificável em "
              + ("um deles." if len(attributed) == 1 else f"{len(attributed)} deles."))
    return {**claim, **result, "citation_status": "sem citação", "citation_origin": "mencao_autoral" if matching else "inferida_rag",
            "citation_reason": reason, "citation_documents": attributed, "attribution_score": ranking,
            "evidence": verified, "recommendation": f"Considere citar {title}, após conferir a passagem.",
            "needs_review": True, "assessment": "fonte sugerida", "severity": "revisão", "complementary": [],
            "hallucination_risk": None, "hallucination_signals": [],
            "confidence": estimate_confidence(result["verdict"], verified, pending=True)}


DIAGNOSTIC_ACTIONS = {
    "sem_bibliografia": "Forneça a bibliografia da tese.",
    "autor_institucional": "Importe a publicação da instituição na biblioteca ou, se ela já estiver lá, informe a instituição como autora nos metadados.",
    "ano_divergente": "Confira o ano na bibliografia e nos metadados da fonte.",
    "grafia_divergente": "Confira a grafia do autor na bibliografia e nos metadados.",
    "metadados_incompletos": "Complete os metadados da fonte na biblioteca.",
    "ausente": "Importe a fonte citada na biblioteca.",
    "referencia_ambigua": "Escolha a fonte na conferência de referências.",
}


def official_reference(run, claim, candidates):
    catalog = run.get("bibliography_entries", run.get("bibliography", ""))
    marker = claim["citation"]
    orgs = institutions_in(marker + " " + " ".join(references(marker, catalog)))
    matches = [doc for doc in run["corpus"] if doc["id"] in candidates]
    orgs.update(org for doc in matches for org in institutions_in(doc["metadata"].get("authors") or ""))
    if not orgs or not quantities(claim["quote"], skip=marker):
        return {}
    years = {year[:4] for year in YEAR.findall(marker)}
    official = {doc["metadata"]["url"] for doc in matches if doc["metadata"].get("url")
                and institutions_in(doc["metadata"].get("authors") or "") & orgs
                and (not years or article_years(doc["metadata"]) & set(years))}
    return {"numeric_institutional": True, "recommendation": "Confira o valor na publicação oficial.",
            **({"official_url": next(iter(official))} if len(official) == 1 else {})}


def unresolved_citation(run, claim, unresolved):
    corpus = run["corpus"]
    catalog = run.get("bibliography_entries")
    if catalog is None:
        catalog = bibliography_catalog(run.get("bibliography", ""), corpus)
    details = []
    for marker, state, matches in unresolved:
        reason, ids = citation_diagnostic(marker, catalog, corpus, matches if state == "ambígua" else ())
        details.append({"citation": marker, "reason": reason, "candidates": ids})
    ambiguous = any(item["reason"] == "referencia_ambigua" for item in details)
    reason = "Há mais de uma fonte possível para esta citação." if ambiguous else "A referência citada não foi localizada na biblioteca."
    if ambiguous:
        candidates = {key for item in details for key in item["candidates"]}
        names = [doc["metadata"].get("title") or doc.get("name") or doc["id"] for doc in corpus if doc["id"] in candidates]
        if names:
            reason += " Confira " + ", ".join(names[:4]) + "."
    finding = indeterminate(claim, reason, "referencia_ambigua" if ambiguous else "fonte_nao_localizada")
    finding.update(verdict="indeterminada" if ambiguous else SOURCE_UNAVAILABLE, citation_diagnostics=details,
                   recommendation=DIAGNOSTIC_ACTIONS[details[0]["reason"]] if details else DIAGNOSTIC_ACTIONS["ausente"])
    if not ambiguous:
        finding.pop("reason_code", None)
    official = official_reference(run, claim, {key for item in details for key in item["candidates"]})
    if official:
        finding.update(official)
    elif not ambiguous and claim_profile() != "rapido" and CLAIM.get() is not None and corpus:
        inferred = verify_uncited(run, {**claim, "citation": "", "citation_origin": "sem_atribuicao", "citation_mention": None})
        if inferred["verdict"] in {"sustentada", "parcial"}:
            finding["alternative_support"] = {key: inferred[key] for key in
                                              ("verdict", "citation_origin", "citation_reason", "evidence", "recommendation")}
        finding["complementary"] = inferred.get("complementary", [])
    return finding


def citation_sources(run, citation):
    corpus = run["corpus"]
    bibliography = run.get("bibliography_entries", run["bibliography"])
    choices = run.get("scope", {}).get("citation_choices")
    marker = [citation, bibliography, run.get("index_identity") or corpus, choices]
    return step("fonte_resolvida", marker, lambda: resolve_sources(citation, bibliography, corpus, choices=choices))


@time_stage("desambiguacao")
def disambiguate(run, claim, query, candidates):
    """Judge an ambiguous reference against each candidate and keep the only one that addresses the claim."""
    outcomes = []
    for document in candidates[:3]:
        result, first, _ = evaluate(run, claim, query, [document])
        if result:
            outcomes.append((document, result, first))
    conclusive = [item for item in outcomes if item[1]["verdict"] in CONCLUSIVE]
    if len({item[1]["verdict"] for item in conclusive}) == 1:
        # Several candidates may agree (for example two versions of the same article): any of them will do.
        return conclusive[0]
    if not conclusive and outcomes and all(item[1]["verdict"] == OUTSIDE_SCOPE for item in outcomes):
        return outcomes[0]
    return None


LOG = logging.getLogger(__name__)


def timed(function):
    """Log how long each claim took and how much of it went to reranking and NLI."""
    @wraps(function)
    def wrapper(run, claim):
        take_stats()
        started = time.perf_counter()
        try:
            return flag_risk(function(run, claim), run.get("bibliography") or "")
        finally:
            LOG.info("Claim timing %s", dump({"run_id": run.get("id"), "claim_id": claim.get("claim_id"),
                                              "total_s": round(time.perf_counter() - started, 2), **take_stats()}))
    return wrapper


@timed
@query_embedding_scope
def audit_claim(run, claim):
    citation = claim["citation"]
    query = claim["claim"] if claim["claim"] == claim["quote"] else claim["claim"] + "\n" + claim["quote"]
    first = None
    if not citation:
        return verify_uncited(run, claim)
    ids, unresolved = citation_sources(run, citation)
    states = {state for _, state, _ in unresolved}
    claim = {**claim, "citation_status": "localizada" if ids else "ambígua" if "ambígua" in states else "não localizada",
             "citation_documents": ids}
    if citation and ids:
        result, first, failure = evaluate(run, claim, query, ids)
        if result is None:
            return indeterminate(claim, *failure)
    elif citation:
        candidates = list(dict.fromkeys(item for _, state, found in unresolved if state == "ambígua" for item in found))
        chosen = disambiguate(run, claim, query, candidates) if candidates else None
        if chosen:
            ids = [chosen[0]]
            result, first = note(chosen[1], "Referência ambígua: a fonte foi escolhida pelo conteúdo; confirme-a."), chosen[2]
            claim = {**claim, "citation_status": "desambiguada", "citation_documents": ids}
            unresolved = [item for item in unresolved if item[1] != "ambígua"]
        else:
            return unresolved_citation(run, claim, unresolved)
    if unresolved:
        result = note(result, *(f"{marker}: referência {state}" for marker, state, _ in unresolved))
    if claim.get("citation_link") == "fim do parágrafo" and result["verdict"] in CRITICAL | {OUTSIDE_SCOPE}:
        result = note(result, "A citação foi associada pelo fim do parágrafo; confirme se ela sustenta esta frase.")
    if claim["extraction_review"]:
        result = note(result, "O texto da tese veio de uma página marcada para revisão de extração; confira o original.")
    if any(e["review_required"] for e in result["evidence"]):
        result = note(result, "A evidência vem de uma página da fonte marcada para revisão de extração; confira o PDF.")
    repeated = bool(result.pop("second_reading", False)) and first is not None and first["verdict"] == result["verdict"]
    other_ids = [item["id"] for item in run["corpus"] if item["id"] not in ids]
    complementary = {}
    # Related sources are only suggestions: hybrid search is enough, without the expensive reranking.
    deferred = claim_profile() != "rigoroso" and CLAIM.get() is not None and bool(other_ids)
    with measure("complementares", count=int(not deferred and bool(other_ids))):
        related = [] if deferred else retrieve(run["project"], query, other_ids, 20, 6, rerank=False)
    for row in related:
        complementary[row["document"]] = {"document": row["document"], "name": row["name"], "page": row["page"]}
    missing_numbers, conflicts = [], []
    if result["verdict"] not in {OUTSIDE_SCOPE, "indeterminada"} and result["evidence"]:
        quotes = " ".join(e["quote"] for e in result["evidence"])
        context = quotes + " " + " ".join(chunk_texts([e["chunk_id"] for e in result["evidence"] if e.get("chunk_id")]))
        missing_numbers, _ = compare_numbers(claim["quote"], context, citation=citation)
        _, conflicts = compare_numbers(claim["quote"], quotes, citation=citation)
        conflicts = [item for item in conflicts if item["thesis"] in missing_numbers]
    if conflicts and result["verdict"] == "sustentada":
        # A different value for the same unit cannot fully support the claim.
        result = note({**result, "verdict": "parcial", "model_verdict": result.get("model_verdict", "sustentada")},
                      *(f"Valor divergente: a tese informa {item['thesis']} e a fonte {', '.join(item['source'])}."
                        for item in conflicts))
    agreement = None
    if result["evidence"] and nli.enabled():
        texts = dict(chunk_text_pairs([e["chunk_id"] for e in result["evidence"] if e.get("chunk_id")]))
        agreement = nli.evidence_agreement(claim["claim"], [
            nli.premise_for(e["quote"], texts.get(e.get("chunk_id"), "")) for e in result["evidence"]])
    independent = False
    if agreement:
        entails, contradicts = agreement
        result = {**result, "inference": {"entailment": round(entails, 3), "contradiction": round(contradicts, 3)}}
        if result["verdict"] == "sustentada" and contradicts >= nli.STRONG:
            result = note(result, "O modelo de inferência local lê a evidência como contradição; confira a classificação.")
        elif result["verdict"] in CRITICAL and entails >= nli.STRONG:
            result = note(result, "O modelo de inferência local lê a evidência como confirmação; confira a classificação.")
        independent = (result["verdict"] == "sustentada" and entails >= nli.STRONG) or (
            result["verdict"] == "contraditória" and contradicts >= nli.STRONG)
    # Without a citation, "não sustentada" only means that the library does not cover the claim.
    high = result["verdict"] in CRITICAL and not (claim.get("citation_status") == "sem citação"
                                                  and result["verdict"] == "não sustentada")
    pending = bool(result["missing_information"]) or (bool(missing_numbers) and not high)
    confidence = estimate_confidence(result["verdict"], result["evidence"], cited=True,
                                     repeated=repeated, pending=pending, independent=independent)
    return {**claim, **result, **official_reference(run, claim, ids), "complementary": list(complementary.values()), "complementary_pending": deferred, "numbers_to_review": missing_numbers,
            "numeric_conflicts": conflicts,
            "needs_review": result["needs_review"] or high or bool(missing_numbers) or result["verdict"] == OUTSIDE_SCOPE,
            "severity": "alta" if high else "revisão" if result["verdict"] != "sustentada" or missing_numbers else "baixa",
            "assessment": "suspeita" if high else "avaliação assistida", "confidence": confidence}

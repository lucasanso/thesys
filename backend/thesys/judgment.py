import re

from pydantic import ValidationError

from .citations import resolve_sources
from .confidence import estimate_confidence
from .db import db, dump
from .evidence import MODEL_CLASSES, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence
from .llm import BOOLEAN, STRING, InvalidJSON, Refused, Truncated, array, cached_response, call, object_schema, save_response
from .retrieval import passage_windows, query_embedding_scope, retrieve, search_terms

NUMBERS = re.compile(r"(?<!\w)[+-]?\d+(?:[.,]\d+)?\s*(?:%|mg|kg|mm|cm|mL|µg|°C)?")


def indeterminate(claim, reason):
    return {**claim, "verdict": "indeterminada", "issue_types": [], "rationale": reason, "evidence": [],
            "recommendation": "Confira a referência e acrescente o artigo ou providencie uma extração revisada.",
            "needs_review": True, "missing_information": [reason], "severity": "revisão",
            "assessment": "pendente", "complementary": [],
            "confidence": estimate_confidence("indeterminada", [], extraction_issue=claim.get("extraction_issue"))}


def judge(run, claim, rows, expanded):
    references = {str(index): row["id"] for index, row in enumerate(rows, 1)}
    payload = {"claim": claim["claim"], "thesis_sentence": claim["quote"], "citation": claim["citation"],
               "cited_evidence": [
                   {"chunk_id": str(index), "source": row["name"], "section": row["section"], "text": row["text"]}
                   for index, row in enumerate(rows, 1)
               ], "expanded": expanded}
    cache_key, cached = cached_response(run["project"], "judgment", run["prompt"],
                                       [claim["citation"], run["corpus"], references, payload, "v2"])
    if cached is not None:
        return cached, None

    schema = object_schema(
        verdict={"type": "string", "enum": list(MODEL_CLASSES)}, issue_types=array(STRING), rationale=STRING,
        evidence=array(object_schema(chunk_id={"type": "string", "enum": list(references)}, quote=STRING)),
        recommendation=STRING, needs_review=BOOLEAN, missing_information=array(STRING),
    )
    instruction = (
        "Você verifica se a fonte citada sustenta uma afirmação de uma tese. thesis_sentence é o trecho original da "
        "tese e claim é a afirmação extraída dele. Os trechos em cited_evidence vêm do artigo citado e podem estar "
        "em outro idioma, usar sinônimos, paráfrases ou termos técnicos equivalentes: avalie o sentido, não a "
        "coincidência de palavras. Use sustentada quando a fonte afirma o mesmo conteúdo, ainda que com outras "
        "palavras; parcial quando sustenta apenas parte, generaliza ou omite condições, população ou limitações; "
        "contraditória quando a mesma população e medida têm resultados explicitamente incompatíveis; não "
        "sustentada somente na busca ampliada, quando os trechos tratam do tema e não sustentam a afirmação. Use "
        "indeterminada apenas quando nenhum trecho trata do assunto da afirmação. Para cada evidência, copie em "
        "quote uma ou mais frases exatas do campo text, sem traduzir, incluindo os acentos, e use o chunk_id desse "
        "trecho. Toda classificação diferente de indeterminada exige ao menos uma evidência. Justifique e sugira "
        "uma revisão em uma frase curta para cada campo."
    )
    for attempt in range(3):
        try:
            raw = call(run["project"], run["id"], "judgment",
                       instruction + ("" if attempt == 0 else " Na tentativa anterior, as citações não foram "
                                      "encontradas literalmente: copie frases curtas exatamente como aparecem em text."),
                       payload, schema, page=claim["location"]["page"])
            result = Judgment.model_validate(raw)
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
        if (result.verdict in MODEL_CLASSES and evidence is not None
                and (evidence or result.verdict == "indeterminada")):
            answer = result.model_dump()
            answer["evidence"] = evidence
            save_response(run["project"], cache_key, answer)
            return answer, None
        reason = "O modelo não forneceu uma passagem verificável da fonte."
    return None, reason


def reconcile(first, second):
    """Combine the initial and expanded judgments without discarding consistent evidence."""
    critical = {"contraditória", "não sustentada"}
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


@query_embedding_scope
def audit_claim(run, claim):
    citation = claim["citation"]
    if claim["extraction_review"]:
        return indeterminate(claim, "O texto da tese está marcado para revisão de extração.")
    if not citation:
        from .deep_analysis import analyze_claim

        return analyze_claim(run, claim)
    ids, unresolved = resolve_sources(citation, run.get("bibliography_entries", run["bibliography"]), run["corpus"],
                                      choices=run["scope"].get("citation_choices"))
    states = {state for _, state in unresolved}
    claim = {**claim, "citation_status": "localizada" if ids else "ambígua" if "ambígua" in states else "não localizada",
             "citation_documents": ids}
    query = claim["claim"] if claim["claim"] == claim["quote"] else claim["claim"] + "\n" + claim["quote"]
    if not ids:
        detail = "; ".join(f"{marker}: referência {state}" for marker, state in unresolved[:5])
        result = indeterminate(claim, "Referência ambígua." if "ambígua" in states and len(unresolved) == 1
                               else (detail + ".") if detail else "Referência não localizada na biblioteca.")
        if "ambígua" not in states:
            related = retrieve(run["project"], query, [item["id"] for item in run["corpus"]], 60, 6,
                               allow_lexical_fallback=True, unrestricted=True)
            result.update(verdict=SOURCE_UNAVAILABLE, recommendation="Importe o artigo citado na Biblioteca.",
                          complementary=[{key: row[key] for key in ("document", "name", "page")} for row in related])
        return result
    candidates = retrieve(run["project"], query, ids, 20, 7)
    initial = fit(candidates[:6], query=query)
    first, reason = judge(run, claim, initial, False) if initial else (None, "A busca não encontrou evidências no artigo citado.")
    ambiguous = (not first or first["verdict"] in {"contraditória", "não sustentada", "indeterminada"}
                 or any(e["review_required"] for e in first["evidence"]))
    result = first
    if ambiguous:
        expanded = fit(retrieve(run["project"], query, ids, 40, 15), query=query)
        second, second_reason = judge(run, claim, expanded, True) if expanded else (None, reason)
        result = reconcile(first, second)
        if result is None:
            return indeterminate(claim, second_reason or reason or "Evidência insuficiente nos trechos recuperados.")
        if result.pop("disagreement", False):
            return indeterminate(claim, "Alerta crítico aguarda confirmação independente.")
        if result["verdict"] == "não sustentada":
            with db() as conn:
                count = conn.execute("SELECT count(*) FROM chunks WHERE document IN (SELECT value FROM json_each(?))",
                                     (dump(ids),)).fetchone()[0]
            if len(expanded) < count:
                result = {**result, "needs_review": True, "missing_information": [
                    *result["missing_information"],
                    "A recuperação ampliada não cobriu todo o artigo; confira o restante da fonte."]}
    if result and unresolved:
        result = {**result, "needs_review": True, "missing_information": [
            *result["missing_information"], *(f"{marker}: referência {state}" for marker, state in unresolved)]}
    if not result or any(e["review_required"] for e in result["evidence"]):
        return indeterminate(claim, "Trechos recuperados exigem revisão de extração.")
    other_ids = [item["id"] for item in run["corpus"] if item["id"] not in ids]
    complementary = {}
    for row in retrieve(run["project"], query, other_ids, 20, 6):
        complementary[row["document"]] = {"document": row["document"], "name": row["name"], "page": row["page"]}
    source_numbers = set(NUMBERS.findall(" ".join(e["quote"] for e in result["evidence"])))
    claim_numbers = {v.strip() for v in NUMBERS.findall(claim["quote"].replace(citation, ""))}
    missing_numbers = sorted(claim_numbers - {v.strip() for v in source_numbers})
    high = result["verdict"] in {"contraditória", "não sustentada"}
    pending = bool(result["missing_information"]) or (bool(missing_numbers) and not high)
    confidence = estimate_confidence(result["verdict"], result["evidence"], cited=True,
                                     repeated=ambiguous and first is not None and first["verdict"] == result["verdict"],
                                     pending=pending)
    return {**claim, **result, "complementary": list(complementary.values()), "numbers_to_review": missing_numbers,
            "needs_review": result["needs_review"] or high or bool(missing_numbers),
            "severity": "alta" if high else "revisão" if result["verdict"] != "sustentada" or missing_numbers else "baixa",
            "assessment": "suspeita" if high else "avaliação assistida", "confidence": confidence}

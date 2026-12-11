import re

from pydantic import ValidationError

from .citations import resolve_sources
from .confidence import estimate_confidence
from .db import db, dump
from .evidence import JUDGE_CLASSES, NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence
from .llm import BOOLEAN, STRING, InvalidJSON, Refused, Truncated, array, cached_response, call, object_schema, save_response
from .retrieval import passage_windows, query_embedding_scope, retrieve, search_terms

NUMBERS = re.compile(r"(?<!\w)[+-]?\d+(?:[.,]\d+)?\s*(?:%|mg|kg|mm|cm|mL|µg|°C)?")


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


def indeterminate(claim, reason, code="outro"):
    return {**claim, "verdict": "indeterminada", "reason_code": code, "issue_types": [], "rationale": reason, "evidence": [],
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
                                       [claim["citation"], run["corpus"], references, payload, "v3"])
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


def evaluate(run, claim, query, ids):
    """Judge a claim against the given sources; return (result, first judgment, failure reason and code)."""
    candidates = retrieve(run["project"], query, ids, 20, 7)
    initial = fit(candidates[:6], query=query)
    if initial:
        first, reason = judge(run, claim, initial, False)
    else:
        first, reason = None, "A busca não encontrou trechos no artigo citado."
    code = "avaliacao_invalida" if initial else "sem_trechos_recuperados"
    ambiguous = (not first or first["verdict"] in CRITICAL | {OUTSIDE_SCOPE, "indeterminada"}
                 or any(e["review_required"] for e in first["evidence"]))
    if not ambiguous:
        return first, first, None
    expanded = fit(retrieve(run["project"], query, ids, 40, 15), query=query)
    second, second_reason = judge(run, claim, expanded, True) if expanded else (None, reason)
    if expanded:
        code = "avaliacao_invalida" if second is None else code
    result = reconcile(first, second)
    if result is not None:
        result = {**result, "second_reading": True}
    if result is None:
        return None, first, (second_reason or reason or "Evidência insuficiente nos trechos recuperados.", code)
    if result.pop("disagreement", False):
        return None, first, ("Alerta crítico aguarda confirmação independente: as duas leituras divergiram.",
                             "divergencia_critica")
    if result["verdict"] == "indeterminada":
        return None, first, (result["rationale"] or "Os trechos recuperados não tratam da afirmação.",
                             "evidencia_insuficiente")
    if result["verdict"] == "não sustentada":
        with db() as conn:
            count = conn.execute("SELECT count(*) FROM chunks WHERE document IN (SELECT value FROM json_each(?))",
                                 (dump(ids),)).fetchone()[0]
        if len(expanded) < count:
            result = note(result, "A recuperação ampliada não cobriu todo o artigo; confira o restante da fonte.")
    return result, first, None


def note(result, *messages):
    return {**result, "needs_review": True, "missing_information": [*result["missing_information"], *messages]}


def no_reference(claim, run, query):
    """A factual claim without a citation is a problem of the thesis, not a failed verification."""
    related = retrieve(run["project"], query, [item["id"] for item in run["corpus"]], 20, 6,
                       allow_lexical_fallback=True) if run["corpus"] else []
    reason = "A afirmação não tem citação no trecho da tese."
    return {**claim, "citation_status": "sem citação", "verdict": NO_REFERENCE, "issue_types": ["sem referência"],
            "rationale": reason, "evidence": [], "needs_review": True, "missing_information": [reason],
            "recommendation": "Acrescente a referência que sustenta a afirmação"
                              + (" (veja as fontes relacionadas da biblioteca)." if related else "."),
            "severity": "revisão", "assessment": "pendente",
            "complementary": [{key: row[key] for key in ("document", "name", "page")} for row in related],
            "confidence": estimate_confidence(NO_REFERENCE, [])}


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


@query_embedding_scope
def audit_claim(run, claim):
    citation = claim["citation"]
    query = claim["claim"] if claim["claim"] == claim["quote"] else claim["claim"] + "\n" + claim["quote"]
    if not citation:
        return no_reference(claim, run, query)
    ids, unresolved = resolve_sources(citation, run["bibliography"], run["corpus"],
                                      choices=run["scope"].get("citation_choices"))
    states = {state for _, state, _ in unresolved}
    claim = {**claim, "citation_status": "localizada" if ids else "ambígua" if "ambígua" in states else "não localizada"}
    first = None
    if ids:
        result, first, failure = evaluate(run, claim, query, ids)
        if result is None:
            return indeterminate(claim, *failure)
    else:
        candidates = list(dict.fromkeys(item for _, state, found in unresolved if state == "ambígua" for item in found))
        chosen = disambiguate(run, claim, query, candidates) if candidates else None
        if chosen:
            ids = [chosen[0]]
            result, first = note(chosen[1], "Referência ambígua: a fonte foi escolhida pelo conteúdo; confirme-a."), chosen[2]
            claim = {**claim, "citation_status": "desambiguada"}
            unresolved = [item for item in unresolved if item[1] != "ambígua"]
        elif candidates:
            names = [item["metadata"].get("title") or item.get("name") or item["id"]
                     for item in run["corpus"] if item["id"] in candidates]
            return indeterminate(claim, "Referência ambígua entre: " + "; ".join(names[:4]) + ".", "referencia_ambigua")
        else:
            detail = "; ".join(f"{marker}: referência {state}" for marker, state, _ in unresolved[:5])
            result = indeterminate(claim, (detail + ".") if detail else "Referência não localizada na biblioteca.")
            related = retrieve(run["project"], query, [item["id"] for item in run["corpus"]], 20, 6, allow_lexical_fallback=True)
            result.update(verdict=SOURCE_UNAVAILABLE, recommendation="Importe o artigo citado na Biblioteca.",
                          complementary=[{key: row[key] for key in ("document", "name", "page")} for row in related])
            result.pop("reason_code")
            return result
    if unresolved:
        result = note(result, *(f"{marker}: referência {state}" for marker, state, _ in unresolved))
    if claim["extraction_review"]:
        result = note(result, "O texto da tese veio de uma página marcada para revisão de extração; confira o original.")
    if any(e["review_required"] for e in result["evidence"]):
        result = note(result, "A evidência vem de uma página da fonte marcada para revisão de extração; confira o PDF.")
    repeated = bool(result.pop("second_reading", False)) and first is not None and first["verdict"] == result["verdict"]
    other_ids = [item["id"] for item in run["corpus"] if item["id"] not in ids]
    complementary = {}
    for row in retrieve(run["project"], query, other_ids, 20, 6):
        complementary[row["document"]] = {"document": row["document"], "name": row["name"], "page": row["page"]}
    source_numbers = set(NUMBERS.findall(" ".join(e["quote"] for e in result["evidence"])))
    claim_numbers = {v.strip() for v in NUMBERS.findall(claim["quote"].replace(citation, ""))}
    missing_numbers = sorted(claim_numbers - {v.strip() for v in source_numbers})
    if result["verdict"] == OUTSIDE_SCOPE:
        missing_numbers = []
    high = result["verdict"] in CRITICAL
    pending = bool(result["missing_information"]) or (bool(missing_numbers) and not high)
    confidence = estimate_confidence(result["verdict"], result["evidence"], cited=True,
                                     repeated=repeated,
                                     pending=pending)
    return {**claim, **result, "complementary": list(complementary.values()), "numbers_to_review": missing_numbers,
            "needs_review": result["needs_review"] or high or bool(missing_numbers) or result["verdict"] == OUTSIDE_SCOPE,
            "severity": "alta" if high else "revisão" if result["verdict"] != "sustentada" or missing_numbers else "baixa",
            "assessment": "suspeita" if high else "avaliação assistida", "confidence": confidence}

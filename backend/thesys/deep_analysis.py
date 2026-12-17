"""Verify extracted claims against the project's article library."""
import math
import os

from .audit import fit, indeterminate, normalize
from .execution import CLAIM, claim_profile, step
from .comparison import CAUSAL_CLAIM, compare_batch, find_documented_limit
from .confidence import estimate_confidence
from .evidence import NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE
from .judgment import citation_sources, official_reference, queries, unresolved_citation, verify_uncited
from .llm import Paused, ProviderError, TechnicalFailure, inference_identity
from .retrieval import query_embedding_scope, retrieve
from . import decisor, verification

VERSION = "deep-analysis-2"
CRITICAL_VERDICTS = {"contraditória", "não sustentada"}


def comparable_measure(judgment):
    checks = judgment.get("scope_checks", {})
    return checks.get("measure") == "direto" and any(checks.get(key) in {"direto", "parcial"}
                                                    for key in ("population", "conditions"))


def weigh_evidence(judgment, cited):
    match = judgment["scope_match"]
    verdict = judgment["verdict"]
    if verdict == "indeterminada" and not judgment["evidence"]:
        return judgment
    if not cited and verdict in CRITICAL_VERDICTS:
        return {**judgment, "verdict": NO_REFERENCE, "needs_review": True,
                "rationale": "Considere citar uma fonte que sustente a afirmação."}
    if match == "direto":
        return judgment
    if match == "parcial" and verdict in {"sustentada", "parcial"}:
        if verdict == "parcial":
            return judgment
        return {**judgment, "verdict": "parcial", "needs_review": True,
                "rationale": "A evidência recuperada cobre apenas parte da afirmação. Confira as demais condições no material original."}
    if match == "incerto" and verdict in {"sustentada", "parcial"} and comparable_measure(judgment):
        return {**judgment, "verdict": "parcial", "needs_review": True,
                "rationale": judgment["rationale"] + " A medida é comparável. Ainda há incerteza em outra dimensão do escopo."}
    if (match in {"parcial", "incerto"} and verdict == "contraditória" and cited and judgment["evidence"]
            and comparable_measure(judgment)):
        # The cited article reports the same measure with another result: a reviewer must see it, even if the
        # population or conditions are only partly comparable.
        return {**judgment, "needs_review": True,
                "rationale": judgment["rationale"] + " Confira população e condições: o escopo é só parcialmente comparável."}
    if match == "incompatível":
        reason = "A passagem recuperada trata de população, condições ou medidas diferentes das descritas na afirmação."
        if cited and judgment["evidence"]:
            return {**judgment, "verdict": OUTSIDE_SCOPE, "rationale": reason, "needs_review": True}
    elif verdict == "indeterminada":
        return judgment
    else:
        reason = "As passagens recuperadas não permitem confirmar se as condições da fonte e da afirmação são comparáveis."
    return {**judgment, "verdict": "indeterminada", "rationale": reason}


def calibrate(result, confidence):
    """O-02: replaces the heuristic score with the trained decisor's probability, when DECISOR_MODEL is set."""
    score = decisor.calibrated({**result, "confidence": confidence})
    if score is None:
        return confidence
    return {**confidence, "score": score, "method": "decisor-calibrado", "heuristic_score": confidence.get("score")}


def prioritize_sources(rows):
    selected, remaining = [], []
    per_document = {}
    for row in rows:
        document = row["document"]
        count = per_document.get(document, 0)
        (selected if count < 2 else remaining).append(row)
        per_document[document] = count + 1
    return selected + remaining


@query_embedding_scope
def analyze_claim(run, claim):
    corpus = run["corpus"]
    if claim.get("extraction_status") == "sem_afirmacao":
        return indeterminate(claim, "O trecho foi lido, mas não contém uma afirmação factual identificada para verificar.", "sem_afirmacao")
    if claim.get("extraction_status") == "sem_citacao":
        finding = indeterminate({**claim, "citation_status": "sem citação"}, "O modo de auditoria de citações pulou este trecho sem referência.")
        return {**finding, "needs_review": False, "recommendation": "", "assessment": "fora do filtro"}
    citation = claim["citation"]
    if not citation and corpus:
        return verify_uncited(run, claim)
    cited, unresolved = citation_sources(run, citation) if citation else ([], [])
    ambiguous = any(state == "ambígua" for _, state, _ in unresolved)
    citation_status = ("localizada" if cited else "ambígua" if ambiguous else "não localizada") if citation else "sem citação"
    claim = {**claim, "citation_status": citation_status, "citation_documents": cited}
    all_ids = [doc["id"] for doc in corpus]
    query = claim["claim"]
    search_query = query if query == claim["quote"] else f"{query}\n{claim['quote']}"
    if citation and not cited:
        return unresolved_citation(run, claim, unresolved)
    ids = cited
    if not ids:
        return indeterminate(claim, "A biblioteca do projeto não tem artigos disponíveis para verificar a afirmação.")
    causal = bool(CAUSAL_CLAIM.search(normalize(claim["quote"])))

    # Most cited articles are in English: the translated query is what BM25 and the reranker match, and without it
    # the passage that settles the claim was missing from the first 8 in 12% to 24% of the claims (docs 4.2).
    searches = queries(run, claim, search_query, ids)
    if causal and len(cited) == 1:
        searches = [search + " causalidade desenho observacional causal inference observational design" for search in searches]

    def evidence_rows(candidate_limit, limit):
        found = {}
        for search in searches:
            rows = step("evidencias_recuperadas", [run.get("index_identity"), search, ids, candidate_limit, limit],
                        lambda: retrieve(run["project"], search, ids, candidate_limit, limit,
                                         allow_lexical_fallback=True, passage_size=1400))
            for row in rows:
                previous = found.get(row["id"])
                if previous is None or row.get("rerank_score", -math.inf) > previous.get("rerank_score", -math.inf):
                    found[row["id"]] = row
        rows = list(found.values())
        if any("rerank_score" in row for row in rows):
            rows.sort(key=lambda row: -row.get("rerank_score", -math.inf))
        usable = [row for row in rows if not row["review"]][:limit]
        return fit(prioritize_sources(usable) if len(ids) > 1 else usable, budget=6800, query=searches[0])

    def settle(evidence, verdicts):
        """Indeterminate after the readings: let the numbers and the NLI model decide, if they agree with a reading."""
        checks = verification.independent_checks(query, claim["quote"], evidence, citation)
        verdict = verification.settle_indeterminate(evidence, verdicts, checks, cited)
        if not verdict:
            return None
        quoted = [item for item in evidence if item["document"] in cited] or evidence
        return {"verdict": verdict, "evidence": quoted, "scope_match": "incerto", "needs_review": True,
                "missing_information": [], "issue_types": [], "settled_by": "verificacao_independente",
                "rationale": "As leituras não concluíram; a checagem numérica e o modelo de inferência local "
                             f"leem a evidência citada como {verdict}. Confira as passagens."}

    rows = evidence_rows(20, 8) if ids else []
    if not rows:
        return indeterminate(claim, "A busca não encontrou trechos extraídos que permitam verificar a afirmação.", "sem_trechos_recuperados")

    original_excerpt = claim.get("extraction_status") == "trecho_original"
    cascade = bool(os.environ.get("LLM_FIRST_READING_MODEL", "").strip())

    def compare(evidence, *, second_reading=False, tiebreak=False):
        context = {**run, "current_page": claim.get("location", {}).get("page")}
        stage = "desempate" if tiebreak else "segunda_leitura" if second_reading else "primeira_leitura"
        cheap_first = cascade and not (second_reading or tiebreak)
        purpose = "deep_analysis_first" if cheap_first else "deep_analysis"
        result = step(stage, [inference_identity(), run.get("prompt"), query, claim["quote"], evidence, original_excerpt,
                              purpose],
                      lambda: compare_batch(context, query, evidence, purpose=purpose, second_reading=second_reading,
                                            target_excerpt=None if original_excerpt else claim["quote"],
                                            **({"tiebreak": True} if tiebreak else {})),
                      accept=lambda value: value["verdict"] != "indeterminada")
        uses_citation = any(item["document"] in cited for item in result["evidence"])
        return weigh_evidence(result, uses_citation)

    verified_limit = {}
    if not original_excerpt and causal and len(cited) == 1:
        for row in rows:
            limit = find_documented_limit(query, claim["quote"], row)
            if limit.get("explicit_limitation"):
                verified_limit = {**limit, "issue_types": ["limitação metodológica"], "missing_information": []}
                break
    first = verified_limit or compare(rows)
    if cascade and not verified_limit and first["verdict"] in {"sustentada", "parcial"}:
        # The cheap reading is kept only when an independent check confirms it; otherwise the strong model decides.
        confirm = verification.independent_checks(query, claim["quote"], first["evidence"], citation)
        inference = confirm["inference"] or {}
        if confirm["conflicts"] or inference.get("entailment", 0.) < verification.nli.STRONG:
            first = compare(rows, second_reading=True)
    judgment = first
    repeated = False
    readings = []
    if not verified_limit and (first["verdict"] in CRITICAL_VERDICTS or first["verdict"] in {"indeterminada", OUTSIDE_SCOPE}):
        expanded = evidence_rows(40, 16) or rows
        seen = {(row["id"], row["start"], row["end"]) for row in rows}
        has_new_evidence = any((row["id"], row["start"], row["end"]) not in seen for row in expanded)
        explicit_limit = first["verdict"] == "não sustentada" and first.get("explicit_limitation")
        if cited and first["verdict"] == "não sustentada" and not (has_new_evidence or explicit_limit):
            return {**indeterminate(claim, "A busca ampliada não trouxe outros trechos da fonte citada para confirmar a falta de sustentação.", "divergencia_critica"),
                    "evidence": first["evidence"], "scope_match": first["scope_match"]}
        if first["verdict"] in CRITICAL_VERDICTS or has_new_evidence:
            judgment = compare(expanded, second_reading=True)
            repeated = first["verdict"] == judgment["verdict"]
            if not cited and first["verdict"] in CRITICAL_VERDICTS and judgment["verdict"] == "indeterminada":
                judgment = {**judgment, "rationale": "Uma segunda leitura das passagens não confirmou a classificação inicial."}
        if first["verdict"] != judgment["verdict"] and first["evidence"] and judgment["evidence"]:
            attempts = [first, judgment]
            try:
                third = compare(expanded, tiebreak=True)
                attempts.append(third)
            except (ProviderError, TechnicalFailure):
                raise
            except Paused:
                third = None
            readings = [{key: item[key] for key in ("verdict", "rationale", "scope_match")} for item in attempts]
            agreed = third and next((item for item in (first, judgment)
                if item["verdict"] == third["verdict"] not in {"indeterminada", OUTSIDE_SCOPE}
                and item["scope_match"] == third["scope_match"]
                and {source["document"] for source in item["evidence"]}.intersection(
                    source["document"] for source in third["evidence"])), None)
            if agreed:
                judgment, repeated = third, True
            else:
                evidence = {(item["document"], item["quote"]): item
                            for result in attempts for item in result["evidence"]}
                settled = settle(list(evidence.values()), [item["verdict"] for item in attempts if item])
                if settled:
                    judgment = settled
                else:
                    reason = (f"As leituras divergiram entre {first['verdict']} e {judgment['verdict']}. "
                              "Confira as passagens originais antes de concluir.")
                    return {**indeterminate(claim, reason), "evidence": list(evidence.values()), "scope_match": "incerto",
                            "readings": readings}
    if judgment["verdict"] == "indeterminada":
        settled = settle(judgment["evidence"], [item["verdict"] for item in (first, judgment)
                                                if item["verdict"] != "indeterminada"])
        if not settled:
            return {**indeterminate(claim, judgment["rationale"]), "evidence": judgment["evidence"],
                    "scope_match": judgment["scope_match"]}
        judgment = settled
    # O-01: numbers and NLI, as in the audit flow.
    checks = verification.independent_checks(query, claim["quote"], judgment["evidence"], citation)
    judgment, independent = verification.apply_checks(judgment, checks)

    verdict = judgment["verdict"]
    used = {evidence["document"] for evidence in judgment["evidence"]}
    used_citation = bool(used.intersection(cited))
    missing_information = [*judgment["missing_information"], *(f"{marker}: referência {state}" for marker, state, _ in unresolved)]
    requires_review = bool(judgment["needs_review"] or missing_information or (used and not used_citation))
    complementary = {row["document"]: {key: row[key] for key in ("document", "name", "page", "format")}
                     for row in rows if row["document"] not in used}
    deferred = CLAIM.get() is not None and claim_profile() != "rigoroso" and any(doc["id"] not in cited for doc in corpus)
    return {**claim, **judgment, **official_reference(run, claim, cited),
            **({"readings": readings} if readings else {}), "missing_information": missing_information,
            "complementary_pending": deferred,
            "assessment": "análise assistida", "severity": "revisão" if verdict != "sustentada" or requires_review else "baixa",
            "needs_review": requires_review or verdict != "sustentada", "complementary": list(complementary.values()),
            "numbers_to_review": checks["missing_numbers"], "numeric_conflicts": checks["conflicts"],
            "confidence": calibrate({**claim, **judgment, "readings": readings, "numbers_to_review": checks["missing_numbers"],
                                     "numeric_conflicts": checks["conflicts"]},
                                    estimate_confidence(verdict, judgment["evidence"], cited=used_citation,
                                                        repeated=repeated, pending=requires_review,
                                                        extraction_issue=claim.get("extraction_issue"),
                                                        independent=independent))}

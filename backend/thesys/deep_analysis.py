"""Verify extracted claims against the project's article library."""
import os

from .audit import fit, indeterminate, normalize
from .execution import CLAIM, claim_profile, step
from .comparison import CAUSAL_CLAIM, compare_batch, find_documented_limit
from .confidence import estimate_confidence
from .evidence import NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE
from .judgment import cited_passages, official_reference, queries, verify_claim
from .llm import Paused, ProviderError, TechnicalFailure, inference_identity
from .numbers import different_scope
from .retrieval import query_embedding_scope, retrieve
from . import decisor, extension, verification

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
    # What the reader concluded still counts as a reading when numbers and NLI settle the claim.
    return {**judgment, "verdict": "indeterminada", "rationale": reason,
            **({"read_verdict": verdict} if match != "incompatível" else {})}


def calibrate(result, confidence):
    """O-02: replaces the heuristic score with the trained decisor's probability, when DECISOR_MODEL is set."""
    score = decisor.calibrated({**result, "confidence": confidence})
    if score is None:
        return confidence
    return {**confidence, "score": score, "method": "decisor-calibrado", "heuristic_score": confidence.get("score"),
            "level": "alta" if score >= 75 else "moderada" if score >= 55 else "baixa"}


@query_embedding_scope
def analyze_claim(run, claim):
    """Every exit gets the calibrated confidence (O-02), the uncited and unresolved ones included."""
    result = analyze(run, claim)
    if (result.get("verdict") in {"indeterminada", OUTSIDE_SCOPE} and result.get("citation_documents")
            and claim.get("citation_origin") != "herdada"):
        changed = verification.changed_designator(claim, result, result["citation_documents"])
        if changed:
            result = {key: value for key, value in result.items() if key not in {"confidence", "reason_code", "readings"}}
            result = {**result, **changed, "severity": "alta", "assessment": "análise assistida",
                      "confidence": estimate_confidence("contraditória", changed["evidence"], cited=True)}
    confidence = result.get("confidence") or {}
    if confidence.get("method") == "decisor-calibrado" or result.get("verdict") == "indeterminada":
        return result
    return {**result, "confidence": calibrate(result, confidence)}


def analyze(run, claim):
    corpus = run["corpus"]
    if claim.get("extraction_status") == "sem_afirmacao":
        return indeterminate(claim, "O trecho foi lido, mas não contém uma afirmação factual identificada para verificar.", "sem_afirmacao")
    if claim.get("extraction_status") == "sem_citacao":
        finding = indeterminate({**claim, "citation_status": "sem citação"}, "O modo de auditoria de citações pulou este trecho sem referência.")
        return {**finding, "needs_review": False, "recommendation": "", "assessment": "fora do filtro"}
    if not corpus and not claim["citation"]:
        return indeterminate(claim, "A biblioteca do projeto não tem artigos disponíveis para verificar a afirmação.")
    return verify_claim(run, claim, read_cited=deep_cited)


def deep_cited(run, claim, search_query, cited, unresolved, *, chosen):
    """The readings, and what they cannot settle: text pasted from a PDF and findings extended beyond the source."""
    quote = extension.without_line_numbers(claim["quote"], cited)
    read = claim
    if quote != claim["quote"]:
        read = {**claim, "quote": quote,
                "claim": quote if claim["claim"] == claim["quote"] else extension.without_line_numbers(claim["claim"], cited)}
    rows = []
    result = read_source(run, read, search_query, cited, unresolved, chosen=chosen, collected=rows)
    # A text that says it goes beyond the cases studied is read again even when the readings found it supported.
    overreach = result["verdict"] == "sustentada" and extension.WIDENING.search(quote)
    if ((result["verdict"] in {"indeterminada", OUTSIDE_SCOPE} or overreach) and len(cited) == 1 and not chosen
            and claim.get("citation_origin") != "herdada"):
        widened = extension.extended_finding(run, read, rows)
        if widened:
            result = {key: value for key, value in result.items() if key not in {"reason_code", "library_match"}}
            result = {**result, **widened, "severity": "revisão", "assessment": "análise assistida",
                      "confidence": estimate_confidence("parcial", widened["evidence"], cited=True, pending=True)}
        elif result["verdict"] == "indeterminada" and not any(
                item["verdict"] not in {"indeterminada", OUTSIDE_SCOPE} for item in result.get("readings") or []):
            names = extension.absent_names(quote, cited)
            if names:
                result = {**result, "verdict": OUTSIDE_SCOPE, "scope_match": "incompatível",
                          "rationale": f"A fonte citada nunca menciona {', '.join(names)}. Confira se a referência é desta frase."}
            elif not result.get("evidence") and not unresolved:
                # The deep search reread the source and no reading could quote a passage about the claim.
                result = {**result, "verdict": OUTSIDE_SCOPE, "library_match": "relacionada",
                          "rationale": "A busca não encontrou na fonte citada nenhuma passagem que trate desta afirmação. "
                                       f"Confira se a referência é desta frase. {result.get('rationale') or ''}".strip()}
    return {**result, "quote": claim["quote"], "claim": claim["claim"]}


def read_source(run, claim, search_query, cited, unresolved, *, chosen, collected):
    query, citation, corpus = claim["claim"], claim["citation"], run["corpus"]
    causal = bool(CAUSAL_CLAIM.search(normalize(claim["quote"])))

    # Most cited articles are in English: the translated query is what BM25 and the reranker match, and without it
    # the passage that settles the claim was missing from the first 8 in 12% to 24% of the claims (docs 4.2).
    searches = queries(run, claim, search_query, cited)
    if causal and len(cited) == 1:
        searches = [search + " causalidade desenho observacional causal inference observational design" for search in searches]

    def evidence_rows(candidate_limit, limit, *, previous=(), anchors=(), rerank_top=None):
        ranked = cited_passages(run, searches, cited, candidate_limit, limit, search=retrieve,
                                passage_size=1400, rerank_top=rerank_top)
        # Exclude already read windows before spending the next context budget. A cropped
        # fragment is not a new candidate just because fit() shifted its offsets.
        fresh = [row for row in ranked if not any(
            row["id"] == old["id"] and row["start"] >= old["start"] and row["end"] <= old["end"]
            for old in previous)]
        selected = fresh
        if anchors:
            anchor_ids = {row["id"] for row in anchors}
            selected = [*anchors, *(row for row in fresh if row["id"] not in anchor_ids)]
            selected.extend(row for row in previous if row["id"] not in anchor_ids)
        return fit(selected, budget=6800, query=searches[0])

    def settle(evidence, verdicts):
        """Indeterminate after the readings: let the numbers and the NLI model decide, if they agree with a reading."""
        if (claim.get("citation_origin") == "herdada" or len({e["document"] for e in evidence}) > 1
                or any(item.get("review_required") or different_scope(claim["quote"], item["quote"])
                       for item in evidence)):
            return None
        quoted = [item for item in evidence if item["document"] in cited]
        checks = verification.independent_checks(query, claim["quote"], quoted, citation)
        verdict = verification.settle_indeterminate(quoted, verdicts, checks, cited)
        if not verdict:
            return None
        return {"verdict": verdict, "evidence": quoted, "scope_match": "incerto", "needs_review": True,
                "missing_information": [], "issue_types": [], "settled_by": "verificacao_independente",
                "rationale": "As leituras não concluíram; a checagem numérica e o modelo de inferência local "
                             f"leem a evidência citada como {verdict}. Confira as passagens."}

    rows = evidence_rows(20, 8)
    if not rows:
        return indeterminate(claim, "A busca não encontrou trechos extraídos que permitam verificar a afirmação.", "sem_trechos_recuperados")
    collected.extend(rows)

    original_excerpt = claim.get("extraction_status") == "trecho_original"
    cascade = bool(os.environ.get("LLM_FIRST_READING_MODEL", "").strip())

    def compare(evidence, *, second_reading=False, tiebreak=False, stage=None):
        context = {**run, "current_page": claim.get("location", {}).get("page")}
        stage = stage or ("desempate" if tiebreak else "segunda_leitura" if second_reading else "primeira_leitura")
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

    # A sentence the source has word for word needs no reading; an inherited citation may not be of this sentence.
    verified_limit = (verification.copied_sentence(run["project"], claim["quote"], cited, citation) or {}
                      if claim.get("citation_origin") != "herdada" else {})
    if not verified_limit and not original_excerpt and causal and len(cited) == 1:
        for row in rows:
            limit = find_documented_limit(query, claim["quote"], row)
            if limit.get("explicit_limitation"):
                verified_limit = {**limit, "issue_types": ["limitação metodológica"], "missing_information": []}
                break
    first = verified_limit or compare(rows)
    if cascade and not verified_limit and first["verdict"] in {"indeterminada", OUTSIDE_SCOPE}:
        # The first context contains the highest ranked passages. Let the main reader see
        # them too before replacing them with less relevant ones in the expanded search.
        first = compare(rows, second_reading=True)
    elif cascade and not verified_limit and first["verdict"] in {"sustentada", "parcial"}:
        # The cheap reading is kept only when an independent check confirms it; otherwise the strong model decides.
        confirm = verification.independent_checks(query, claim["quote"], first["evidence"], citation)
        inference = confirm["inference"] or {}
        if confirm["missing_numbers"] or confirm["conflicts"] or inference.get("entailment", 0.) < verification.nli.STRONG:
            first = compare(rows, second_reading=True)
    judgment = first
    repeated = False
    readings = []
    expanded = []
    if not verified_limit and (first["verdict"] in CRITICAL_VERDICTS or first["verdict"] in {"indeterminada", OUTSIDE_SCOPE}):
        used_ids = {item.get("chunk_id") for item in first["evidence"]}
        anchors = [row for row in rows if row["id"] in used_ids][:2] or rows[:1]
        expanded = evidence_rows(40, 16, previous=rows, anchors=anchors) or rows
        seen = {(row["id"], row["start"], row["end"]) for row in rows}
        has_new_evidence = any((row["id"], row["start"], row["end"]) not in seen for row in expanded)
        explicit_limit = first["verdict"] == "não sustentada" and first.get("explicit_limitation")
        if cited and first["verdict"] == "não sustentada" and not (has_new_evidence or explicit_limit):
            return {**indeterminate(claim, "A busca ampliada não trouxe outros trechos da fonte citada para confirmar a falta de sustentação.", "divergencia_critica"),
                    "evidence": first["evidence"], "scope_match": first["scope_match"]}
        if first["verdict"] in CRITICAL_VERDICTS or has_new_evidence:
            judgment = compare(expanded, second_reading=True)
            repeated = first["verdict"] == judgment["verdict"]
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
    if (judgment["verdict"] == "indeterminada" and cited and len(cited) <= 2 and not verified_limit
            and not any(item["document"] in cited for item in judgment["evidence"])):
        # R-40: in 48 of the 70 indeterminate results of the Tese set the readings quoted nothing, because the passage
        # was past the 12 the reranker orders. Before concluding, rerank 60 candidates of the cited source and read
        # once more the passages not read yet.
        deeper = evidence_rows(60, 24, previous=[*rows, *expanded], rerank_top=60)
        if deeper:
            last = compare(deeper[:8], second_reading=True, stage="busca_profunda")
            if last["verdict"] != "indeterminada":
                judgment = {**last, "needs_review": True}
    if judgment["verdict"] == "indeterminada":
        concluded = [item.get("read_verdict") or item["verdict"] for item in (first, judgment)]
        settled = settle(judgment["evidence"], [verdict for verdict in concluded if verdict != "indeterminada"])
        if not settled:
            if (cited and not unresolved and not judgment["evidence"]
                    and first["scope_match"] == judgment["scope_match"] == "incompatível"):
                # Every reading, the deep search included, found the cited source to be about something else. Nothing
                # can be quoted to show an absence, and for lack of a quote the finding was reported as a doubt.
                reason = ("As passagens encontradas na fonte citada tratam de outro assunto. Confira se a referência é desta "
                          "frase e se a obra localizada é a citada. ")
                return {**indeterminate(claim, reason + judgment["rationale"]), "verdict": OUTSIDE_SCOPE,
                        "scope_match": "incompatível", "library_match": "relacionada"}
            return {**indeterminate(claim, judgment["rationale"]), "evidence": judgment["evidence"],
                    "scope_match": judgment["scope_match"]}
        judgment = settled
    # O-01: numbers and NLI, as in the audit flow.
    judgment, checks, independent = verification.verify_result(claim, judgment)

    verdict = judgment["verdict"]
    used = {evidence["document"] for evidence in judgment["evidence"]}
    used_citation = bool(used.intersection(cited))
    missing_information = [*judgment["missing_information"], *(f"{marker}: referência {state}" for marker, state, _ in unresolved)]
    if chosen:
        missing_information.append("Referência ambígua. Confira a fonte selecionada pelo conteúdo.")
    if claim.get("source_note"):
        missing_information.append(claim["source_note"])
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

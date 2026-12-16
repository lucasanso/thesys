"""Public entry points shared by the citation audit and deep analysis."""
from .citations import CITATION_ORIGINS, citation_indices, citation_preview, grounded_citation, references, resolve
from .evidence import CLASSES, LEGACY_NO_REFERENCE, NO_REFERENCE, NONCONCLUSIVE, OUTSIDE_SCOPE, Judgment, Quote, literal_evidence, normalize, quote_span
from .extraction import draft_claims as extract_claims
from .judgment import REASONS, audit_claim, fit, indeterminate
from .llm import call
from .segmentation import excerpt_spans, split_thesis


def draft_claims(run, part):
    return extract_claims(run, part, complete=call)


def metrics(results):
    counts = dict.fromkeys(CLASSES, 0)
    groups = {origin: [] for origin in CITATION_ORIGINS}
    reasons = {}
    eligible = []
    for result in results:
        verdict = result["verdict"]
        counts[verdict] += 1
        if verdict == "indeterminada":
            code = result.get("reason_code") if result.get("reason_code") in REASONS else "outro"
            reasons[code] = reasons.get(code, 0) + 1
        if result.get("extraction_status") in {"sem_afirmacao", "sem_citacao", "localizacao_nao_confirmada"}:
            continue
        eligible.append(result)
        if result.get("citation_origin") in groups:
            groups[result["citation_origin"]].append(result)

    checked = [result for result in eligible if result["verdict"] not in NONCONCLUSIVE]
    cited = [result for result in checked if result.get("citation_origin") in {"explicita", "herdada"} or
             not result.get("citation_origin") and result.get("citation_status") != "sem citação"]
    value = {"sustentada": 1, "parcial": .5}
    score = sum(value.get(result["verdict"], 0) for result in cited)
    by_origin = {}
    for origin, rows in groups.items():
        graded = [row for row in rows if row["verdict"] not in NONCONCLUSIVE]
        by_origin[origin] = 100 * sum(value.get(row["verdict"], 0) for row in graded) / len(graded) if graded else None
    attributed = sum(len(rows) for origin, rows in groups.items() if origin != "sem_atribuicao")
    origin_total = sum(map(len, groups.values()))
    assessed = len(checked) + counts[OUTSIDE_SCOPE] + counts[NO_REFERENCE] + counts[LEGACY_NO_REFERENCE]
    return {"counts": counts, "citation_origins": {key: len(rows) for key, rows in groups.items()},
            "iff_by_origin": by_origin, "attribution_rate": 100 * attributed / origin_total if origin_total else None,
            "iff": 100 * score / len(cited) if cited else None, "iff_denominator": len(cited),
            "integrity": 100 * score / assessed if assessed else None, "assessed": assessed,
            "coverage": 100 * len(checked) / len(eligible) if eligible else None, "verified": len(cited), "total": len(eligible),
            "uncited_evaluated": len(checked) - len(cited),
            "hallucination_risk": {level: sum(result.get("hallucination_risk") == level for result in results)
                                   for level in ("alta", "moderada")},
            "indeterminate_reasons": [{"code": code, "label": REASONS[code], "count": count}
                                      for code, count in sorted(reasons.items(), key=lambda item: -item[1])]}

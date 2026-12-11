"""Public entry points shared by the citation audit and deep analysis."""
from .citations import citation_indices, citation_preview, grounded_citation, references, resolve
from .evidence import CLASSES, NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence, normalize, quote_span
from .extraction import draft_claims as extract_claims
from .judgment import REASONS, audit_claim, fit, indeterminate
from .llm import call
from .segmentation import excerpt_spans, split_thesis


def draft_claims(run, part):
    return extract_claims(run, part, complete=call)


def metrics(results):
    counts = dict.fromkeys(CLASSES, 0)
    for result in results:
        counts[result["verdict"]] += 1
    # Uncited claims are classified against the library, but the fidelity index measures the cited sources only.
    uncited = [result for result in results if result.get("citation_status") == "sem citação"
               and result["verdict"] in {"sustentada", "parcial", "contraditória", "não sustentada"}]
    verified = (sum(counts.values()) - counts["indeterminada"] - counts[OUTSIDE_SCOPE] - counts[SOURCE_UNAVAILABLE]
                - counts[NO_REFERENCE] - len(uncited))
    total = sum(counts.values())
    score = (counts["sustentada"] + 0.5 * counts["parcial"]
             - sum(1 if item["verdict"] == "sustentada" else 0.5 if item["verdict"] == "parcial" else 0 for item in uncited))
    reasons = {}
    for result in results:
        if result["verdict"] == "indeterminada":
            code = result.get("reason_code") if result.get("reason_code") in REASONS else "outro"
            reasons[code] = reasons.get(code, 0) + 1
    # Citations that point to the wrong subject and factual claims without a source count against integrity,
    # so a thesis cannot raise its score by leaving claims uncited or citing unrelated work.
    assessed = verified + counts[OUTSIDE_SCOPE] + counts[NO_REFERENCE] + len(uncited)
    checked = verified + len(uncited)
    return {"counts": counts, "iff": 100 * score / verified if verified else None,
            "integrity": 100 * score / assessed if assessed else None, "assessed": assessed,
            "coverage": 100 * checked / total if total else None, "verified": verified, "total": total,
            "uncited_evaluated": len(uncited),
            "hallucination_risk": {level: sum(result.get("hallucination_risk") == level for result in results)
                                   for level in ("alta", "moderada")},
            "indeterminate_reasons": [{"code": code, "label": REASONS[code], "count": count}
                                      for code, count in sorted(reasons.items(), key=lambda item: -item[1])]}

"""Public entry points shared by the citation audit and deep analysis."""
from .citations import CITATION_ORIGINS, citation_indices, citation_preview, grounded_citation, references, resolve
from .evidence import CLASSES, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence, normalize, quote_span
from .extraction import draft_claims as extract_claims
from .judgment import audit_claim, fit, indeterminate
from .llm import call
from .segmentation import excerpt_spans, split_thesis


def draft_claims(run, part):
    return extract_claims(run, part, complete=call)


def metrics(results, *, include_unverified=False):
    counts = dict.fromkeys(CLASSES, 0)
    origins = dict.fromkeys(CITATION_ORIGINS, 0)
    excluded = 0
    for result in results:
        counts[result["verdict"]] += 1
        if include_unverified and result.get("extraction_status") in {"sem_afirmacao", "sem_citacao", "localizacao_nao_confirmada"}:
            excluded += 1
            continue
        origin = result.get("citation_origin")
        if origin in origins:
            origins[origin] += 1
    verified = sum(counts.values()) - counts["indeterminada"] - counts[OUTSIDE_SCOPE] - counts[SOURCE_UNAVAILABLE]
    total = sum(counts.values()) - excluded
    score = counts["sustentada"] + 0.5 * counts["parcial"]
    denominator = total if include_unverified else verified
    return {"counts": counts, "citation_origins": origins, "iff_denominator": denominator,
            "iff": 100 * score / denominator if denominator and verified else None,
            "coverage": 100 * verified / total if total else None, "verified": verified, "total": total}

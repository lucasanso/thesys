"""Public entry points shared by the citation audit and deep analysis."""
from .citations import citation_indices, citation_preview, grounded_citation, references, resolve
from .evidence import CLASSES, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence, normalize, quote_span
from .extraction import draft_claims as extract_claims
from .judgment import audit_claim, fit, indeterminate
from .llm import call
from .segmentation import excerpt_spans, split_thesis


def draft_claims(run, part):
    return extract_claims(run, part, complete=call)


def metrics(results):
    counts = dict.fromkeys(CLASSES, 0)
    for result in results:
        counts[result["verdict"]] += 1
    verified = sum(counts.values()) - counts["indeterminada"] - counts[OUTSIDE_SCOPE] - counts[SOURCE_UNAVAILABLE]
    total = sum(counts.values())
    score = counts["sustentada"] + 0.5 * counts["parcial"]
    return {"counts": counts, "iff": 100 * score / verified if verified else None,
            "coverage": 100 * verified / total if total else None, "verified": verified, "total": total}

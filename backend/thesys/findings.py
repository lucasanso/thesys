"""Shared finding defaults for verifications without a conclusive result."""
from .confidence import estimate_confidence


def indeterminate(claim, reason, code="outro"):
    return {**claim, "verdict": "indeterminada", "reason_code": code, "issue_types": [], "rationale": reason, "evidence": [],
            "recommendation": "Confira a referência e acrescente o artigo ou providencie uma extração revisada.",
            "needs_review": True, "missing_information": [reason], "severity": "revisão",
            "assessment": "pendente", "complementary": [],
            "confidence": estimate_confidence("indeterminada", [], extraction_issue=claim.get("extraction_issue"))}

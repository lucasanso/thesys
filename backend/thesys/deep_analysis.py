"""Verify extracted claims against the project's article library."""
from .audit import fit, indeterminate, resolve
from .comparison import compare_batch
from .confidence import estimate_confidence
from .retrieval import retrieve

VERSION = "deep-analysis-1"


def analyze_claim(run, claim):
    corpus = run["corpus"]
    if claim.get("extraction_status") == "sem_afirmacao":
        return indeterminate(claim, "O trecho foi lido, mas não contém uma afirmação factual identificada para verificar.")
    citation = claim["citation"]
    cited = resolve(citation, run["bibliography"] or citation, corpus) if citation else []
    citation_status = ("localizada" if len(cited) == 1 else "ambígua" if cited else "não localizada") if citation else None
    claim = {**claim, "citation_status": citation_status}
    ids = cited if len(cited) == 1 else [doc["id"] for doc in corpus]
    if not ids:
        return indeterminate(claim, "A biblioteca do projeto não tem artigos disponíveis para verificar a afirmação.")

    query = claim["claim"]

    def evidence_rows(candidate_limit, limit):
        rows = retrieve(run["project"], query, ids, candidate_limit, limit, allow_lexical_fallback=True)
        return fit([row for row in rows if not row["review"]], budget=6800)

    rows = evidence_rows(20, 5)
    if not rows:
        return indeterminate(claim, "A busca não encontrou trechos extraídos que permitam verificar a afirmação.")

    first = compare_batch(run, query, rows, purpose="deep_analysis")
    judgment = first
    repeated = False
    if first["verdict"] in {"contraditória", "não sustentada", "indeterminada"}:
        expanded = evidence_rows(40, 12)
        judgment = compare_batch(run, query, expanded or rows, purpose="deep_analysis", second_reading=True)
        repeated = first["verdict"] == judgment["verdict"]
        if judgment["verdict"] in {"contraditória", "não sustentada"} and not repeated:
            return indeterminate(claim, "As duas leituras dos artigos divergiram. Confira os resultados no original.")
    if judgment["verdict"] == "indeterminada":
        return indeterminate(claim, judgment["rationale"])

    verdict = judgment["verdict"]
    requires_review = bool(judgment["needs_review"] or judgment["missing_information"] or citation_status not in {None, "localizada"})
    used = {evidence["document"] for evidence in judgment["evidence"]}
    complementary = {row["document"]: {key: row[key] for key in ("document", "name", "page", "format")}
                     for row in rows if row["document"] not in used}
    return {**claim, **judgment, "assessment": "análise assistida", "severity": "revisão" if verdict != "sustentada" or requires_review else "baixa",
            "needs_review": requires_review or verdict != "sustentada", "complementary": list(complementary.values()),
            "confidence": estimate_confidence(verdict, judgment["evidence"], cited=citation_status == "localizada",
                                              repeated=repeated, pending=requires_review)}

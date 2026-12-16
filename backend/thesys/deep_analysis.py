"""Verify extracted claims against the project's article library."""
from .audit import fit, indeterminate, normalize
from .citations import mentioned_sources, resolve_sources
from .comparison import CAUSAL_CLAIM, compare_batch, find_documented_limit
from .confidence import estimate_confidence
from .evidence import OUTSIDE_SCOPE, SOURCE_UNAVAILABLE
from .llm import Paused
from .retrieval import query_embedding_scope, retrieve

VERSION = "deep-analysis-1"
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
    if match == "direto":
        return judgment
    if match == "parcial" and verdict in {"sustentada", "parcial"}:
        if verdict == "parcial":
            return judgment
        return {**judgment, "verdict": "parcial", "needs_review": True,
                "rationale": "A evidência recuperada cobre apenas parte da afirmação. Confira as demais condições no material original."}
    if match == "incerto" and verdict in {"sustentada", "parcial"} and not cited and comparable_measure(judgment):
        return {**judgment, "verdict": "parcial", "needs_review": True,
                "rationale": judgment["rationale"] + " A medida é comparável. Ainda há incerteza em outra dimensão do escopo."}
    if match == "incompatível":
        reason = "A passagem recuperada trata de população, condições ou medidas diferentes das descritas na afirmação."
        if cited and judgment["evidence"]:
            return {**judgment, "verdict": OUTSIDE_SCOPE, "rationale": reason, "needs_review": True}
    elif match == "parcial" and verdict in CRITICAL_VERDICTS and not cited and judgment["evidence"]:
        return {**judgment, "needs_review": True,
                "rationale": judgment["rationale"] + " A conclusão vale para as condições comparáveis da passagem."}
    elif verdict == "indeterminada":
        return judgment
    elif verdict == "não sustentada" and not cited:
        reason = "A busca não encontrou sustentação no material recuperado. A referência original ainda precisa ser conferida."
    else:
        reason = "As passagens recuperadas não permitem confirmar se as condições da fonte e da afirmação são comparáveis."
    return {**judgment, "verdict": "indeterminada", "rationale": reason}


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
        return indeterminate(claim, "O trecho foi lido, mas não contém uma afirmação factual identificada para verificar.")
    if claim.get("extraction_status") == "sem_citacao":
        finding = indeterminate({**claim, "citation_status": "sem citação"}, "O modo de auditoria de citações pulou este trecho sem referência.")
        return {**finding, "needs_review": False, "recommendation": "", "assessment": "fora do filtro"}
    citation = claim["citation"]
    cited, unresolved = resolve_sources(citation, run.get("bibliography_entries", run["bibliography"]), corpus,
                                        choices=run.get("scope", {}).get("citation_choices")) if citation else ([], [])
    ambiguous = any(state == "ambígua" for _, state in unresolved)
    mention = claim.get("citation_mention")
    mentioned = mentioned_sources(mention, corpus) if mention else []
    citation_status = ("localizada" if cited else "ambígua" if ambiguous else "não localizada") if citation else "sem citação"
    claim = {**claim, "citation_status": citation_status, "citation_documents": cited}
    all_ids = [doc["id"] for doc in corpus]
    query = claim["claim"]
    search_query = query if query == claim["quote"] else f"{query}\n{claim['quote']}"
    if citation and not cited:
        related = retrieve(run["project"], search_query, all_ids, 60, 6, allow_lexical_fallback=True,
                           passage_size=1400, unrestricted=True) if all_ids else []
        reason = "Há mais de um artigo possível para esta citação." if ambiguous else "O artigo citado não está identificado na biblioteca."
        action = "Escolha o artigo na conferência de referências." if ambiguous else "Importe o artigo citado na Biblioteca."
        finding = indeterminate(claim, reason)
        return {**finding, "verdict": "indeterminada" if ambiguous else SOURCE_UNAVAILABLE, "recommendation": action,
                "complementary": [{key: row[key] for key in ("document", "name", "page", "format") if key in row} for row in related]}
    ids = cited or mentioned or all_ids
    unrestricted = not (cited or mentioned)
    if mention:
        detail = ("A busca foi limitada aos documentos compatíveis com a menção nos metadados." if mentioned else
                  "A menção não foi localizada nos metadados. A busca consultou toda a biblioteca.")
        claim["citation_reason"] = claim.get("citation_reason", "") + " " + detail
    if not ids:
        return indeterminate(claim, "A biblioteca do projeto não tem artigos disponíveis para verificar a afirmação.")
    causal = bool(CAUSAL_CLAIM.search(normalize(claim["quote"])))

    def evidence_rows(candidate_limit, limit):
        search = search_query
        if causal and len(cited) == 1:
            search += " causalidade desenho observacional causal inference observational design"
        rows = retrieve(run["project"], search, ids, candidate_limit * (3 if unrestricted else 1), limit,
                        allow_lexical_fallback=True, passage_size=1400, unrestricted=unrestricted)
        usable = [row for row in rows if not row["review"]]
        return fit(prioritize_sources(usable) if len(ids) > 1 else usable, budget=6800, query=search)

    rows = evidence_rows(20, 8)
    if not rows:
        return indeterminate(claim, "A busca não encontrou trechos extraídos que permitam verificar a afirmação.")

    original_excerpt = claim.get("extraction_status") == "trecho_original"

    def compare(evidence, *, second_reading=False, tiebreak=False):
        context = {**run, "current_page": claim.get("location", {}).get("page")}
        result = compare_batch(context, query, evidence, purpose="deep_analysis", second_reading=second_reading,
                               target_excerpt=None if original_excerpt else claim["quote"],
                               **({"tiebreak": True} if tiebreak else {}))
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
    judgment = first
    repeated = False
    readings = []
    if not verified_limit and (first["verdict"] in CRITICAL_VERDICTS or first["verdict"] in {"indeterminada", OUTSIDE_SCOPE}):
        expanded = evidence_rows(40, 16) or rows
        seen = {(row["id"], row["start"], row["end"]) for row in rows}
        has_new_evidence = any((row["id"], row["start"], row["end"]) not in seen for row in expanded)
        explicit_limit = first["verdict"] == "não sustentada" and first.get("explicit_limitation")
        if cited and first["verdict"] == "não sustentada" and not (has_new_evidence or explicit_limit):
            return {**indeterminate(claim, "A busca ampliada não trouxe outros trechos da fonte citada para confirmar a falta de sustentação."),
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
                reason = (f"As leituras divergiram entre {first['verdict']} e {judgment['verdict']}. "
                          "Confira as passagens originais antes de concluir.")
                return {**indeterminate(claim, reason), "evidence": list(evidence.values()), "scope_match": "incerto", "readings": readings}
    if (not citation and not mention and judgment["evidence"]
            and (judgment["scope_match"] in {"direto", "parcial"}
                 or judgment["scope_match"] == "incerto" and judgment["verdict"] == "parcial" and comparable_measure(judgment))):
        claim.update(citation_origin="inferida_rag",
                     citation_reason="A busca na biblioteca recuperou passagens verificáveis pertinentes à afirmação.")
    if judgment["verdict"] == "indeterminada":
        return {**indeterminate(claim, judgment["rationale"]), "evidence": judgment["evidence"],
                "scope_match": judgment["scope_match"]}

    verdict = judgment["verdict"]
    used = {evidence["document"] for evidence in judgment["evidence"]}
    used_citation = bool(used.intersection(cited))
    missing_information = [*judgment["missing_information"], *(f"{marker}: referência {state}" for marker, state in unresolved)]
    requires_review = bool(judgment["needs_review"] or missing_information or (used and not used_citation))
    complementary = {row["document"]: {key: row[key] for key in ("document", "name", "page", "format")}
                     for row in rows if row["document"] not in used}
    return {**claim, **judgment, **({"readings": readings} if readings else {}), "missing_information": missing_information,
            "assessment": "análise assistida", "severity": "revisão" if verdict != "sustentada" or requires_review else "baixa",
            "needs_review": requires_review or verdict != "sustentada", "complementary": list(complementary.values()),
            "confidence": estimate_confidence(verdict, judgment["evidence"], cited=used_citation,
                                              repeated=repeated, pending=requires_review,
                                              extraction_issue=claim.get("extraction_issue"))}

import json
import logging
import time
from functools import wraps

from pydantic import ValidationError

from .citations import resolve_sources
from .confidence import estimate_confidence
from .evidence import JUDGE_CLASSES, NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, Judgment, Quote, literal_evidence
from .llm import BOOLEAN, STRING, InvalidJSON, Refused, Truncated, array, cached_response, call, object_schema, save_response
from . import nli
from .risk import flag as flag_risk
from .db import db, dump
from .language import identify_language
from .numbers import compare as compare_numbers
from .retrieval import take_stats
from .retrieval import document_chunks, passage_windows, query_embedding_scope, retrieve, search_terms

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


def researcher_examples(project, limit=4):
    """The researcher's own corrections, used as examples so the judgment follows their criteria."""
    try:
        with db() as conn:
            rows = conn.execute("""
                SELECT r.payload, r.review FROM results r JOIN audits a ON a.id=r.audit
                WHERE a.project=? AND r.review IS NOT NULL ORDER BY a.rowid DESC, r.rowid DESC LIMIT 200
            """, (project,)).fetchall()
    except Exception:
        return []
    return select_examples(rows, limit)


def select_examples(rows, limit=4):
    corrected, confirmed = [], []
    for payload, review in rows:
        prediction, review = json.loads(payload), json.loads(review)
        quote = next((item.get("quote") for item in [review.get("evidence") or {}, *prediction.get("evidence", [])]
                      if item.get("quote")), "")
        if not quote or review.get("verdict") not in JUDGE_CLASSES:
            continue
        example = {"claim": prediction.get("claim", ""), "evidence": quote[:400], "verdict": review["verdict"],
                   "researcher_note": (review.get("note") or "")[:300]}
        (corrected if review["verdict"] != prediction.get("verdict") else confirmed).append(example)
    # Corrections teach the most; one confirmed case keeps the examples balanced.
    chosen = corrected[:limit - 1] + confirmed[:1] if confirmed else corrected[:limit]
    return chosen[:limit]


def judge(run, claim, rows, expanded, *, tiebreak=False, whole=False):
    references = {str(index): row["id"] for index, row in enumerate(rows, 1)}
    hints = nli.read(claim["claim"], rows)
    payload = {"claim": claim["claim"], "thesis_sentence": claim["quote"], "citation": claim["citation"],
               "cited_evidence": [
                   {"chunk_id": str(index), "source": row["name"], "section": row["section"], "text": row["text"],
                    **({"inference_hint": {key: {"sentence": value["sentence"], "probability": value["score"]}
                                           for key, value in hints[row["id"]].items() if value}}
                       if row["id"] in hints else {})}
                   for index, row in enumerate(rows, 1)
               ], "expanded": expanded, **({"tiebreak": True} if tiebreak else {}),
               **({"whole_source": True} if whole else {}),
               **({"uncited": True} if claim.get("citation_status") == "sem citação" else {})}
    examples = researcher_examples(run["project"])
    if examples:
        payload["researcher_examples"] = examples
    cache_key, cached = cached_response(run["project"], "judgment", run["prompt"],
                                       [claim["citation"], run["corpus"], references, payload, "v4"])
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
    if hints:
        instruction += (" inference_hint traz frases que um modelo local de inferência marcou como confirmando "
                        "(entails) ou contradizendo (contradicts) a afirmação: confira-as, mas decida pelo texto.")
    if examples:
        instruction += (" researcher_examples são classificações corrigidas pelo pesquisador deste projeto: siga o "
                        "mesmo critério em casos semelhantes.")
    if claim.get("citation_status") == "sem citação":
        instruction += (" A afirmação não tem citação: cited_evidence traz trechos dos artigos da biblioteca mais "
                        "próximos dela, não de uma fonte citada. Classifique pelo que esses artigos dizem; use fora do "
                        "escopo da fonte quando nenhum deles trata do assunto.")
    if whole:
        instruction += (" cited_evidence contém o(s) artigo(s) inteiro(s): se nenhum trecho sustenta a afirmação, não use "
                        "indeterminada por falta de busca.")
    if tiebreak:
        instruction += (" Duas leituras anteriores divergiram sobre um alerta crítico: leia todos os trechos com "
                        "atenção a população, medida e condições antes de decidir.")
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


def merge(*groups):
    """Interleave ranked result lists without duplicates."""
    seen, merged = set(), []
    for rank in range(max(map(len, groups), default=0)):
        for group in groups:
            if rank < len(group) and group[rank]["id"] not in seen:
                seen.add(group[rank]["id"])
                merged.append(group[rank])
    return merged


def with_neighbors(rows, chunks, hits):
    """Follow each of the first hits with the chunks around it: results and numbers often sit a paragraph away."""
    position = {row["id"]: index for index, row in enumerate(chunks)}
    output, seen = [], set()
    for rank, row in enumerate(rows):
        group = [row]
        index = position.get(row["id"])
        if rank < hits and index is not None:
            group = [chunks[i] for i in (index - 1, index, index + 1)
                     if 0 <= i < len(chunks) and chunks[i]["document"] == row["document"]]
            group = [row if item["id"] == row["id"] else item for item in group]
        for item in group:
            if item["id"] not in seen:
                seen.add(item["id"])
                output.append(item)
    return output


def english_query(run, claim):
    """Translate the claim for lexical search in English sources; the embeddings are already multilingual."""
    payload = {"claim": claim["claim"]}
    key, cached = cached_response(run["project"], "query-en", "v1", payload)
    if cached is not None:
        return cached.get("query", "")
    try:
        raw = call(run["project"], run["id"], "query_translation",
                   "Traduza a afirmação para o inglês técnico usado em artigos científicos, preservando números, "
                   "unidades, populações e termos técnicos. Devolva só a tradução em query.",
                   payload, object_schema(query=STRING), page=claim["location"]["page"])
    except (InvalidJSON, Refused, Truncated):
        return ""
    query = raw.get("query", "") if isinstance(raw, dict) else ""
    if isinstance(query, str) and query.strip():
        save_response(run["project"], key, {"query": query.strip()})
        return query.strip()
    return ""


def queries(run, claim, query, ids):
    found = [query]
    languages = {item["metadata"].get("language") for item in run["corpus"] if item["id"] in ids}
    if "en" in languages and identify_language(claim["claim"] + " " + claim["quote"]) != "en":
        translated = english_query(run, claim)
        if translated:
            found.append(translated)
    return found


def evaluate(run, claim, query, ids):
    """Judge a claim against the given sources; return (result, first judgment, failure reason and code)."""
    chunks = document_chunks(run["project"], ids)
    whole = bool(chunks) and len(fit(chunks)) == len(chunks)
    searches = queries(run, claim, query, ids)
    if whole:
        # The article fits in one request: the model reads all of it and retrieval cannot miss the passage.
        initial = chunks
    else:
        ranked = merge(*(retrieve(run["project"], item, ids, 20, 7) for item in searches))
        initial = fit(with_neighbors(ranked[:6], chunks, 3), query=query)
    if initial:
        first, reason = judge(run, claim, initial, False, whole=whole)
    else:
        first, reason = None, "A busca não encontrou trechos no artigo citado."
    code = "avaliacao_invalida" if initial else "sem_trechos_recuperados"
    ambiguous = (not first or first["verdict"] in CRITICAL | {OUTSIDE_SCOPE, "indeterminada"}
                 or any(e["review_required"] for e in first["evidence"]))
    if not ambiguous:
        return first, first, None
    if whole:
        expanded = chunks
    else:
        ranked = merge(*(retrieve(run["project"], item, ids, 40, 15) for item in searches))
        expanded = fit(with_neighbors(ranked, chunks, 6), query=query)
    second, second_reason = judge(run, claim, expanded, True, whole=whole) if expanded else (None, reason)
    if expanded:
        code = "avaliacao_invalida" if second is None else code
    result = reconcile(first, second)
    if result is not None and result.get("disagreement"):
        # A third reading settles a critical alert; only an unresolved split stays indeterminate.
        third, _ = judge(run, claim, expanded, True, tiebreak=True, whole=whole)
        verdicts = {first["verdict"], second["verdict"]}
        if third and third["verdict"] in verdicts and third["verdict"] != "indeterminada":
            result = note({**third, "tiebreak": True}, "Classificação decidida por uma terceira leitura após divergência.")
        else:
            return None, first, ("Alerta crítico aguarda confirmação independente: as leituras divergiram.",
                                 "divergencia_critica")
    if result is not None:
        result = {**result, "second_reading": True}
    if result is None:
        return None, first, (second_reason or reason or "Evidência insuficiente nos trechos recuperados.", code)
    if result["verdict"] == "indeterminada":
        return None, first, (result["rationale"] or "Os trechos recuperados não tratam da afirmação.",
                             "evidencia_insuficiente")
    if result["verdict"] == "não sustentada" and len(expanded) < len(chunks):
        result = note(result, "A recuperação ampliada não cobriu todo o artigo; confira o restante da fonte.")
    return result, first, None


def chunk_text_pairs(ids):
    if not ids:
        return []
    try:
        with db() as conn:
            return [tuple(row) for row in conn.execute(
                "SELECT id, text FROM chunks WHERE id IN (SELECT value FROM json_each(?))", (dump(list(dict.fromkeys(ids))),))]
    except Exception:
        return []


def chunk_texts(ids):
    return [text for _, text in chunk_text_pairs(ids)]


def note(result, *messages):
    return {**result, "needs_review": True, "missing_information": [*result["missing_information"], *messages]}


def library_candidates(run, query, limit=3):
    """The library articles most related to a claim, by hybrid search with reranking of the top passages."""
    documents = [item["id"] for item in run["corpus"]]
    if not documents:
        return []
    found = []
    for row in retrieve(run["project"], query, documents, 30, 12, allow_lexical_fallback=True):
        if row["document"] not in found:
            found.append(row["document"])
    return found[:limit]


def no_reference(claim, run, query):
    """A factual claim without a citation is a problem of the thesis, not a failed verification."""
    related = retrieve(run["project"], query, [item["id"] for item in run["corpus"]], 20, 6,
                       allow_lexical_fallback=True, rerank=False) if run["corpus"] else []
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


LOG = logging.getLogger(__name__)


def timed(function):
    """Log how long each claim took and how much of it went to reranking and NLI."""
    @wraps(function)
    def wrapper(run, claim):
        take_stats()
        started = time.perf_counter()
        try:
            return flag_risk(function(run, claim), run.get("bibliography") or "")
        finally:
            LOG.info("Claim timing %s", dump({"run_id": run.get("id"), "claim_id": claim.get("claim_id"),
                                              "total_s": round(time.perf_counter() - started, 2), **take_stats()}))
    return wrapper


@timed
@query_embedding_scope
def audit_claim(run, claim):
    citation = claim["citation"]
    query = claim["claim"] if claim["claim"] == claim["quote"] else claim["claim"] + "\n" + claim["quote"]
    first = None
    if not citation:
        # An uncited claim is still verified: against the library articles most related to it.
        ids = library_candidates(run, query)
        claim = {**claim, "citation_status": "sem citação"}
        result, first, _ = evaluate(run, claim, query, ids) if ids else (None, None, None)
        if result is None or result["verdict"] == OUTSIDE_SCOPE:
            return no_reference(claim, run, query)
        unresolved = []
        names = [item["metadata"].get("title") or item.get("name") or item["id"]
                 for item in run["corpus"] if item["id"] in {e["document"] for e in result["evidence"]}]
        result = note({**result, "issue_types": [*result["issue_types"], "sem referência"]},
                      "A afirmação não tem citação: a classificação compara com os artigos da biblioteca.")
        if result["verdict"] in {"sustentada", "parcial"} and names:
            result["recommendation"] = "Cite a fonte que sustenta a afirmação: " + "; ".join(names[:3]) + "."
        elif result["verdict"] in CRITICAL:
            result["recommendation"] = ("A biblioteca não sustenta a afirmação. Revise-a ou cite uma fonte que a "
                                        "sustente.")
    else:
        ids, unresolved = resolve_sources(citation, run["bibliography"], run["corpus"],
                                          choices=run["scope"].get("citation_choices"))
        states = {state for _, state, _ in unresolved}
        claim = {**claim, "citation_status": "localizada" if ids else "ambígua" if "ambígua" in states else "não localizada"}
    if citation and ids:
        result, first, failure = evaluate(run, claim, query, ids)
        if result is None:
            return indeterminate(claim, *failure)
    elif citation:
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
            related = retrieve(run["project"], query, [item["id"] for item in run["corpus"]], 20, 6,
                               allow_lexical_fallback=True, rerank=False)
            result.update(verdict=SOURCE_UNAVAILABLE, recommendation="Importe o artigo citado na Biblioteca.",
                          complementary=[{key: row[key] for key in ("document", "name", "page")} for row in related])
            result.pop("reason_code")
            return result
    if unresolved:
        result = note(result, *(f"{marker}: referência {state}" for marker, state, _ in unresolved))
    if claim.get("citation_link") == "fim do parágrafo" and result["verdict"] in CRITICAL | {OUTSIDE_SCOPE}:
        result = note(result, "A citação foi associada pelo fim do parágrafo; confirme se ela sustenta esta frase.")
    if claim["extraction_review"]:
        result = note(result, "O texto da tese veio de uma página marcada para revisão de extração; confira o original.")
    if any(e["review_required"] for e in result["evidence"]):
        result = note(result, "A evidência vem de uma página da fonte marcada para revisão de extração; confira o PDF.")
    repeated = bool(result.pop("second_reading", False)) and first is not None and first["verdict"] == result["verdict"]
    other_ids = [item["id"] for item in run["corpus"] if item["id"] not in ids]
    complementary = {}
    # Related sources are only suggestions: hybrid search is enough, without the expensive reranking.
    for row in retrieve(run["project"], query, other_ids, 20, 6, rerank=False):
        complementary[row["document"]] = {"document": row["document"], "name": row["name"], "page": row["page"]}
    missing_numbers, conflicts = [], []
    if result["verdict"] not in {OUTSIDE_SCOPE, "indeterminada"} and result["evidence"]:
        quotes = " ".join(e["quote"] for e in result["evidence"])
        context = quotes + " " + " ".join(chunk_texts([e["chunk_id"] for e in result["evidence"] if e.get("chunk_id")]))
        missing_numbers, _ = compare_numbers(claim["quote"], context, citation=citation)
        _, conflicts = compare_numbers(claim["quote"], quotes, citation=citation)
        conflicts = [item for item in conflicts if item["thesis"] in missing_numbers]
    if conflicts and result["verdict"] == "sustentada":
        # A different value for the same unit cannot fully support the claim.
        result = note({**result, "verdict": "parcial", "model_verdict": result.get("model_verdict", "sustentada")},
                      *(f"Valor divergente: a tese informa {item['thesis']} e a fonte {', '.join(item['source'])}."
                        for item in conflicts))
    agreement = None
    if result["evidence"] and nli.enabled():
        texts = dict(chunk_text_pairs([e["chunk_id"] for e in result["evidence"] if e.get("chunk_id")]))
        agreement = nli.evidence_agreement(claim["claim"], [
            nli.premise_for(e["quote"], texts.get(e.get("chunk_id"), "")) for e in result["evidence"]])
    independent = False
    if agreement:
        entails, contradicts = agreement
        result = {**result, "inference": {"entailment": round(entails, 3), "contradiction": round(contradicts, 3)}}
        if result["verdict"] == "sustentada" and contradicts >= nli.STRONG:
            result = note(result, "O modelo de inferência local lê a evidência como contradição; confira a classificação.")
        elif result["verdict"] in CRITICAL and entails >= nli.STRONG:
            result = note(result, "O modelo de inferência local lê a evidência como confirmação; confira a classificação.")
        independent = (result["verdict"] == "sustentada" and entails >= nli.STRONG) or (
            result["verdict"] == "contraditória" and contradicts >= nli.STRONG)
    # Without a citation, "não sustentada" only means that the library does not cover the claim.
    high = result["verdict"] in CRITICAL and not (claim.get("citation_status") == "sem citação"
                                                  and result["verdict"] == "não sustentada")
    pending = bool(result["missing_information"]) or (bool(missing_numbers) and not high)
    confidence = estimate_confidence(result["verdict"], result["evidence"], cited=True,
                                     repeated=repeated, pending=pending, independent=independent)
    return {**claim, **result, "complementary": list(complementary.values()), "numbers_to_review": missing_numbers,
            "numeric_conflicts": conflicts,
            "needs_review": result["needs_review"] or high or bool(missing_numbers) or result["verdict"] == OUTSIDE_SCOPE,
            "severity": "alta" if high else "revisão" if result["verdict"] != "sustentada" or missing_numbers else "baixa",
            "assessment": "suspeita" if high else "avaliação assistida", "confidence": confidence}

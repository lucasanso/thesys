"""Compare every extracted target passage with every selected source batch."""
from itertools import chain

from pydantic import ValidationError

from .audit import CLASSES, Judgment, Quote, indeterminate, literal_evidence
from .confidence import estimate_confidence
from .db import dump
from .llm import BOOLEAN, STRING, Paused, array, cached_response, call, digest, object_schema, save_response

VERSION = "comparison-1"


def passages(pages, size, overlap=0):
    for page in pages:
        text = page["text"]
        start = 0
        while start < len(text):
            end = min(start + size, len(text))
            if end < len(text):
                boundary = max(text.rfind("\n", end - size // 4, end), text.rfind(" ", end - size // 4, end))
                if boundary >= 0:
                    end = boundary + 1
            if text[start:end].strip():
                yield {"page": page["number"], "start": start, "end": end, "text": text[start:end],
                       "review": page["review"], "printed": page["printed"]}
            if end == len(text):
                break
            start = end - overlap


def source_batches(conn, corpus):
    batch = []
    size = 0
    for source in corpus:
        pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (source["id"],))
        for piece in passages(pages, 1800, overlap=160):
            weight = len(dump(piece["text"]).encode()) + 100
            if batch and size + weight > 4200:
                yield batch
                batch, size = [], 0
            batch.append({**piece, "id": f"{source['id']}:{piece['page']}:{piece['start']}", "document": source["id"],
                          "name": source["name"], "format": source["format"], "section": "Fonte de comparação"})
            size += weight
    if batch:
        yield batch


def compare_batch(run, target, rows, *, purpose="comparison", second_reading=False):
    aliases = {str(index): row for index, row in enumerate(rows, 1)}
    payload = {"material": target, "sources": [{"chunk_id": alias, "text": row["text"]} for alias, row in aliases.items()]}
    revision = run["prompt"] if purpose == "deep_analysis" else VERSION
    key, cached = cached_response(run["project"], purpose, revision, [payload, rows, second_reading])
    if cached is not None:
        return cached
    schema = object_schema(verdict={"type": "string", "enum": list(CLASSES)},
                           evidence={**array(object_schema(chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING)),
                                     "minItems": 1, "maxItems": 3},
                           rationale=STRING, recommendation=STRING, needs_review=BOOLEAN,
                           issue_types=array(STRING), missing_information=array(STRING))
    instruction = ("Leia integralmente material e todos os trechos em sources. Avalie as afirmações factuais no material. "
                   "Use sustentada para apoio integral, parcial para apoio a parte do material, contraditória se a fonte "
                   "indicar explicitamente algo incompatível nas mesmas condições, não sustentada se a fonte pertinente "
                   "não justificar a afirmação, ou indeterminada quando faltar informação, contexto ou pertinência. "
                   "Copie em evidence pelo menos uma frase literal de sources com seu chunk_id, inclusive para "
                   "indeterminada. Se uma fonte for muito curta, copie-a inteira. Em rationale, explique em português a relação com o material, incluindo os valores "
                   "relevantes. Seja breve. Não estime percentuais de confiança.")
    if second_reading:
        instruction += " Faça uma segunda leitura independente e confira população, medida, valores e condições do estudo."
    if purpose == "deep_analysis":
        instruction += " Compare os trechos mesmo se estiverem em português e inglês. Preserve as citações no idioma original."
    for attempt in range(2):
        retry = " Copie a citação exatamente como aparece na fonte, sem alterar pontuação ou números." if attempt else ""
        raw = call(run["project"], run["id"], purpose, instruction + retry, payload, schema)
        try:
            judgment = Judgment.model_validate(raw)
        except ValidationError:
            continue
        evidence = literal_evidence([
            Quote(chunk_id=aliases.get(item.chunk_id, {}).get("id", ""), quote=item.quote) for item in judgment.evidence
        ], rows, allow_short_source=True)
        if judgment.verdict in CLASSES and evidence and judgment.rationale.strip() and not any(e["review_required"] for e in evidence):
            result = {**judgment.model_dump(), "evidence": evidence}
            save_response(run["project"], key, result)
            return result
    raise Paused("O modelo não devolveu evidência verificável para um bloco. Retome para tentar novamente.")


def comparison_finding(run, part, index, batches):
    claim = {"claim_id": digest([run["document"], index]), "claim": f"Trecho {index + 1}", "quote": part["text"],
             "citation": "", "location": {"document": run["document"], "page": part["page"],
                                          "start": part["start"], "end": part["end"]}}
    judgments = [compare_batch(run, part["text"], batch) for batch in batches]
    by_verdict = {label: [judgment for judgment in judgments if judgment["verdict"] == label] for label in CLASSES}
    supports = by_verdict["sustentada"] or by_verdict["parcial"]
    conflicts = by_verdict["contraditória"]
    mixed = bool(supports and conflicts)
    if mixed:
        verdict, chosen = "parcial", [supports[0], conflicts[0]]
    elif conflicts:
        verdict, chosen = "contraditória", conflicts
    elif supports:
        verdict, chosen = supports[0]["verdict"], supports
    elif by_verdict["não sustentada"]:
        verdict, chosen = "não sustentada", by_verdict["não sustentada"]
    else:
        return indeterminate(claim, judgments[0]["rationale"])

    # Prefer evidence from distinct parts of the selected sources, keeping the report concise.
    evidence = list({(e["document"], e["page"], e["start"], e["end"]): e for e in
                     chain.from_iterable(item["evidence"][:(1 if mixed else 3)] for item in chosen)}.values())[:8]
    primary = chosen[0]
    pending = mixed or any(item["needs_review"] or item["missing_information"] for item in chosen)
    rationale = " ".join(dict.fromkeys(item["rationale"] for item in chosen[:2]))
    if mixed:
        rationale = "As fontes contêm evidências de apoio e de contradição. " + rationale
    return {**claim, **primary, "verdict": verdict, "evidence": evidence, "rationale": rationale,
            "needs_review": pending or verdict != "sustentada", "severity": "revisão" if pending or verdict != "sustentada" else "baixa",
            "assessment": "comparação integral", "complementary": [],
            "confidence": estimate_confidence(verdict, evidence, pending=pending)}


def comparison_summary(results):
    classes = {item["verdict"] for item in results}
    if len(classes) == 1:
        verdict = next(iter(classes))
    elif classes & {"sustentada", "parcial"}:
        verdict = "parcial"
    elif "contraditória" in classes:
        verdict = "contraditória"
    else:
        verdict = "indeterminada"
    evidence = [quote for item in results for quote in item["evidence"]]
    return {"verdict": verdict, "confidence": estimate_confidence(verdict, evidence, pending=len(classes) > 1)}

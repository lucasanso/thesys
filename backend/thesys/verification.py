"""Independent checks shared by both verification flows (O-01): numbers and local inference (NLI).

The LLM reading decides first; these checks never invent evidence. They only use the literal quotes already
accepted, and they
- turn «sustentada» into «parcial» when the same unit appears in the source with another value, and into
  «contraditória» when the NLI model also reads the evidence as a contradiction; «parcial» and «fora do escopo»
  with such a value become «contraditória»;
- flag a verdict that the NLI model reads the other way;
- settle a reading that ended «indeterminada» with quoted evidence from the cited source, when the numbers and the
  NLI model agree with one of the readings (the largest block of judgment errors in r4: contradictions that ended
  indeterminate);
- tell the confidence estimate whether an independent check confirmed the verdict.
"""
from . import nli
from .db import db, dump
from .numbers import compare as compare_numbers, different_scope, same, swapped_value, written_numbers

CRITICAL = {"contraditória", "não sustentada"}
# Verdicts a numeric conflict confirmed by the NLI model turns into «contraditória».
NUMERIC_OVERRIDE = {"sustentada", "parcial", "fora do escopo da fonte"}
NUMERIC_CONTRADICTION = .5
PARTIAL_READINGS = {"parcial", "fora do escopo da fonte"}


def chunk_text_pairs(ids):
    if not ids:
        return []
    try:
        with db() as conn:
            return [tuple(row) for row in conn.execute(
                "SELECT id, text FROM chunks WHERE id IN (SELECT value FROM json_each(?))", (dump(list(dict.fromkeys(ids))),))]
    except Exception:
        return []


def independent_checks(claim_text, quote_text, evidence, citation=""):
    """Numbers and NLI over the accepted quotes. Returns missing_numbers, conflicts and inference (or None)."""
    checks = {"missing_numbers": [], "conflicts": [], "inference": None}
    if not evidence:
        return checks
    texts = dict(chunk_text_pairs([e["chunk_id"] for e in evidence if e.get("chunk_id")]))
    quotes = " ".join(e["quote"] for e in evidence)
    context = quotes + " " + " ".join(texts.values())
    missing, _ = compare_numbers(quote_text, context, citation=citation)
    checks["missing_numbers"] = missing
    # Do not construct a numerical comparison out of unrelated passages.
    for item in evidence:
        _, conflicts = compare_numbers(quote_text, item["quote"], citation=citation)
        for conflict in conflicts:
            if conflict["thesis"] in missing and conflict not in checks["conflicts"]:
                checks["conflicts"].append(conflict)
        swapped = swapped_value(quote_text, item["quote"], citation=citation)
        # A value the source gives in another passage was not changed: the parallel sentence is about something else.
        if swapped and not elsewhere(swapped["thesis"], item, evidence):
            checks["aligned"] = True
            if all(conflict["thesis"] != swapped["thesis"] for conflict in checks["conflicts"]):
                checks["conflicts"].append(swapped)
    if nli.enabled():
        agreement = nli.evidence_agreement(claim_text, [nli.premise_for(e["quote"], texts.get(e.get("chunk_id"), ""))
                                                        for e in evidence])
        if agreement:
            checks["inference"] = {"entailment": round(agreement[0], 3), "contradiction": round(agreement[1], 3)}
    return checks


def elsewhere(written, item, evidence):
    values = written_numbers(written)[0][0]
    return any(same(values, other) for row in evidence if row is not item for other, _ in written_numbers(row["quote"]))


def verify_result(claim, result):
    """Apply a single scope and attribution policy to the two cited readers."""
    evidence = result["evidence"]
    checks = independent_checks(claim["claim"], claim["quote"], evidence, claim["citation"])
    inherited = claim.get("citation_origin") == "herdada"
    scope = result.get("scope_checks") or {}
    # A source sentence equal to the claim except for one number is in scope, whatever the reading said.
    incompatible = (not checks.get("aligned") and (
                        result.get("scope_match") == "incompatível" or result["verdict"] == "fora do escopo da fonte"
                        or "incompatível" in scope.values())
                    or any(different_scope(claim["quote"], row["quote"]) for row in evidence))
    if inherited or incompatible or any(row.get("review_required") for row in evidence):
        if checks["conflicts"] or (inherited and result["verdict"] in CRITICAL):
            result = note(result, "Confira a atribuição e o escopo antes de concluir pela divergência dos valores.")
        return result, checks, False
    result, independent = apply_checks(result, checks)
    return result, checks, independent


def note(result, *messages):
    return {**result, "needs_review": True, "missing_information": [*result.get("missing_information", []), *messages]}


def apply_checks(result, checks):
    """Applies the checks to a conclusive verdict. Returns (result, independent)."""
    verdict = result["verdict"]
    contradicts = (checks["inference"] or {}).get("contradiction", 0.)
    entailed = (checks["inference"] or {}).get("entailment", 0.) >= nli.STRONG
    if checks["conflicts"] and verdict in NUMERIC_OVERRIDE and (
            verdict in PARTIAL_READINGS or contradicts >= NUMERIC_CONTRADICTION) and not (checks.get("aligned") and entailed):
        # A value the source reports differently, read as a contradiction by the NLI model too: the claim is wrong,
        # not partly right (docs 4.2.2: 848 Tese cases, 10 contradictions fixed and no supported claim changed).
        # A reading that already found the claim partial or out of scope needs no NLI: with a divergent value it is
        # the judge's own rule, one wrong value is a contradiction (docs 4.2.3: 7 of 997 fixed, none broken).
        result = note({**result, "verdict": "contraditória", "model_verdict": result.get("model_verdict", verdict)},
                      *(f"Valor divergente: a tese informa {item['thesis']} e a fonte {', '.join(item['source'])}."
                        for item in checks["conflicts"]))
        verdict = "contraditória"
    elif checks["conflicts"] and verdict == "sustentada":
        result = note({**result, "verdict": "parcial", "model_verdict": result.get("model_verdict", "sustentada")},
                      *(f"Valor divergente: a tese informa {item['thesis']} e a fonte {', '.join(item['source'])}."
                        for item in checks["conflicts"]))
        verdict = "parcial"
    inference = checks["inference"]
    if not inference:
        return result, False
    result = {**result, "inference": inference}
    entails, contradicts = inference["entailment"], inference["contradiction"]
    if verdict == "sustentada" and contradicts >= nli.STRONG:
        result = note(result, "O modelo de inferência local lê a evidência como contradição; confira a classificação.")
    elif verdict in CRITICAL and entails >= nli.STRONG:
        result = note(result, "O modelo de inferência local lê a evidência como confirmação; confira a classificação.")
    independent = (verdict == "sustentada" and entails >= nli.STRONG) or (
        verdict == "contraditória" and contradicts >= nli.STRONG)
    return result, independent


def settle_indeterminate(evidence, readings, checks, cited_documents):
    """A verdict for an indeterminate reading, or None. Only with literal evidence from the cited source."""
    if not evidence or not cited_documents or not {e["document"] for e in evidence} & set(cited_documents):
        return None
    inference = checks.get("inference") or {}
    entails, contradicts = inference.get("entailment", 0.), inference.get("contradiction", 0.)
    readings = set(readings)
    if checks["conflicts"] and (contradicts >= .5 or "contraditória" in readings
                                or checks.get("aligned") and entails < nli.STRONG):
        return "contraditória"
    if contradicts >= nli.STRONG and entails < .2 and (not readings or "contraditória" in readings):
        return "contraditória"
    if (entails >= nli.STRONG and contradicts < .1 and not checks["conflicts"] and not checks["missing_numbers"]
            and readings & {"sustentada", "parcial"}):
        return "parcial" if "parcial" in readings and "sustentada" not in readings else "sustentada"
    return None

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
import logging
import re
import sqlite3
from itertools import islice

from . import nli
from .citations import MARKER_SEPARATOR
from .db import db, dump
from .evidence import quote_form
from .numbers import compare as compare_numbers, different_scope, readings, same, swapped_value, written_numbers

LOG = logging.getLogger(__name__)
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


TOKEN = re.compile(r"[^\W_]+(?:[.,·][^\W_]+)*")
NUMERAL = re.compile(r"\d+(?:[.,·]\d+)*")


def copied_sentence(project, sentence, documents, citation=""):
    """The cited source has this very sentence, or has it with one other number. Returns the judgment or None.

    Only for text in the language of the source. No model and no ranking take part: a literal sentence was missed by the
    search in some articles, and read as uncertain in others. Any other difference, a negation included, decides nothing."""
    for marker in filter(None, citation.split(MARKER_SEPARATOR)):
        sentence = sentence.replace(marker, " ")
    wanted = [match[0].casefold() for match in TOKEN.finditer(quote_form(sentence)[0])]
    if len(wanted) < 8:
        return None
    try:
        with db() as conn:
            rows = conn.execute("""SELECT c.*, d.name, d.format, p.printed, p.review FROM chunks c
                                   JOIN documents d ON d.id=c.document
                                   JOIN pages p ON p.document=c.document AND p.number=c.page
                                   WHERE d.project=? AND d.status='ready' AND p.review=0
                                   AND d.id IN (SELECT value FROM json_each(?)) ORDER BY c.page,c.start""",
                                (project, dump(list(documents)))).fetchall()
    except sqlite3.OperationalError as failure:  # the check is an extra: the readings still decide without it
        LOG.warning("Literal sentence check unavailable type=%s", type(failure).__name__)
        return None
    changed = None
    for row in rows:
        text, ranges = quote_form(row["text"])
        matches = list(TOKEN.finditer(text))
        words = [match[0].casefold() for match in matches]
        for start in range(len(words) - len(wanted) + 1):
            differences = list(islice((index for index, word in enumerate(wanted) if words[start + index] != word), 2))
            if len(differences) > 1 or differences and changed:
                continue
            found = None
            if differences:
                claimed, reported = wanted[differences[0]], words[start + differences[0]]
                if not NUMERAL.fullmatch(claimed) or not NUMERAL.fullmatch(reported):
                    continue
                if not same(readings(claimed.replace("·", ".")), readings(reported.replace("·", "."))):
                    found = (claimed, reported)
            first, last = ranges[matches[start].start()][0], ranges[matches[start + len(wanted) - 1].end() - 1][1]
            evidence = {"chunk_id": row["id"], "quote": row["text"][first:last], "document": row["document"],
                        "name": row["name"], "page": row["page"], "printed": row["printed"], "section": row["section"],
                        "start": row["start"] + first, "end": row["start"] + last, "review_required": False,
                        **({"format": row["format"]} if row["format"] in {"txt", "docx", "html"} else {})}
            if found is None:
                return literal_judgment("sustentada", evidence, "A frase aparece literalmente na fonte citada.",
                                        "Se a frase foi copiada, use aspas e indique a página.")
            changed = literal_judgment("contraditória", evidence, f"A fonte citada traz a mesma frase com outro valor: o texto "
                                       f"informa {found[0]} e a fonte informa {found[1]}.",
                                       "Confira o valor e corrija a afirmação com base na fonte.")
    return changed


DESIGNATOR = re.compile(r"(?<![^\W_])(?:(?P<before>[^\W\d_]{1,8})(?P<link>[-‐‑–]?))?(?P<number>\d{1,4})(?P<after>[^\W\d_]{1,8})?(?![^\W_])")


def designators(text):
    """Names such as TREM-1, 5TSTS and IL6: a number glued to letters says which thing it is, not how much."""
    found = {}
    for match in DESIGNATOR.finditer(text):
        before, after = match["before"] or "", match["after"] or ""
        if len(re.findall(r"[A-ZÀ-Ý]", before + after)) < 2:
            continue
        found.setdefault((before.casefold(), after.casefold()), {})[match["number"]] = match[0]
    return found


def changed_designator(claim, judgment, cited):
    """The source says the same of TREM-1 and the text says TREM-2, a name the source never uses. Or None.

    The readings call this another subject. The sentence with the name of the source must follow from the quoted passage."""
    quotes = [item for item in judgment.get("evidence") or [] if item["document"] in cited]
    written = designators(claim["quote"])
    if not quotes or not written or not nli.enabled():
        return None
    options = []
    for item in quotes:
        known = designators(item["quote"])
        for family, numbers in written.items():
            for number, name in numbers.items():
                if number not in known.get(family, {}):
                    options.extend((item, name, other) for other in known.get(family, {}).values())
    if not options:
        return None
    with db() as conn:
        pages = " ".join(row[0] for row in conn.execute(
            "SELECT text FROM pages WHERE document IN (SELECT value FROM json_each(?))", (dump(list(cited)),)))
    plain = lambda value: re.sub(r"[\s‐‑–-]", "", value).casefold()
    whole = plain(pages)
    options = [option for option in options if plain(option[1]) not in whole][:8]
    if not options:
        return None
    scores = nli.classify([(item["quote"], claim["quote"].replace(name, other)) for item, name, other in options])
    for (item, name, other), (entails, _, contradicts) in zip(options, scores):
        if entails >= nli.STRONG and contradicts < .1:
            return {**literal_judgment("contraditória", item, f"A fonte citada afirma isso de {other}, não de {name}. "
                                       f"{name} não aparece na fonte.", "Confira o nome e corrija a afirmação com base na fonte."),
                    "settled_by": "nome_trocado", "issue_types": ["termo trocado"]}
    return None


def literal_judgment(verdict, evidence, rationale, recommendation):
    return {"verdict": verdict, "evidence": [evidence], "scope_match": "direto", "rationale": rationale,
            "recommendation": recommendation, "needs_review": verdict != "sustentada", "missing_information": [],
            "issue_types": ["divergência numérica"] if verdict != "sustentada" else [], "settled_by": "frase_literal"}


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

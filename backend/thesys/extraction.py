"""Extract claims with locally verified PDF anchors and bounded model responses."""
import logging
import re
from collections import Counter
from typing import NotRequired, TypedDict

from .citations import grounded_citation, link_citation
from .db import dump
from .judgment import indeterminate
from .llm import STRING, InvalidJSON, Refused, Truncated, array, cached_response, digest, enabled, object_schema, save_response
from .messages import EXTRACTION_MESSAGES
from .retrieval import HEADINGS
from .segmentation import excerpt_spans

LOG = logging.getLogger(__name__)
WINDOW = 16
RESPONSE_ERRORS = (Truncated, InvalidJSON, Refused)


class Location(TypedDict):
    document: str
    page: int
    start: int
    end: int


class Claim(TypedDict):
    claim_id: str
    claim: str
    quote: str
    citation: str
    location: Location
    extraction_review: bool
    span_ids: NotRequired[list[str]]
    extraction_issue: NotRequired[str]
    extraction_status: NotRequired[str]
    citation_link: NotRequired[str]


def span_id(value):
    if type(value) is int:
        return str(value)
    match = re.fullmatch(r"[sS]?(\d{1,3})", value.strip()) if isinstance(value, str) else None
    return str(int(match[1])) if match else None


def candidate(text):
    # Keep short factual sentences and citations, including results written as a number and unit.
    return bool(grounded_citation(text, "") or not HEADINGS.fullmatch(text.strip()) and len(text.split()) >= 4
                or (re.search(r"[A-Za-z]", text) and re.search(r"\d\s*(?:%|°|mg|kg|mL)", text)))


def make_claim(run, part, first, last, text, citation="", **data):
    quote = part["text"][first:last]
    location: Location = {"document": run["document"], "page": part["page"],
                          "start": part["start"] + first, "end": part["start"] + last}
    grounded = grounded_citation(quote, citation)
    if not grounded:
        grounded, link = link_citation(part["text"], first, last)
        if link:
            data = {**data, "citation_link": link}
    return Claim(claim_id=digest([location, text]), claim=text, quote=quote,
                 citation=grounded, location=location,
                 extraction_review=bool(part["review"]), **data)


def draft_claims(run, part, *, complete):
    text = part["text"]
    allow_rewrite = enabled("LLM_REWRITE_CLAIMS", True)
    spans = excerpt_spans(text)
    active = [label for label, (first, last) in spans.items() if candidate(text[first:last])]
    if not active or (run["scope"].get("citation_only") and not any(
            grounded_citation(text[first:last], "") for first, last in spans.values())):
        return []
    claims = {}
    failed = {}
    events = Counter()

    def invoke(step, prompt, payload, schema):
        try:
            raw = complete(run["project"], run["id"], step, prompt, payload, schema, page=part["page"])
            return {"claims": raw.get("claims")} if isinstance(raw, dict) else {"error": "falha_modelo_json"}
        except RESPONSE_ERRORS as exc:
            return {"error": exc.code}

    def window(ids):
        payload = {"thesis_excerpt": [{"id": label, "text": text[slice(*spans[label])]} for label in ids],
                   "context": run["scope"].get("context", "")}
        key, cached = cached_response(run["project"], "claims-by-span", "anchor-pairs-1", [run["prompt"], payload])
        if cached is not None and not part.get("retry_extraction"):
            return cached, {}
        anchors_key, anchors = cached_response(run["project"], "claim-anchors", "anchor-pairs-1", [run["prompt"], payload])
        allowed = {"type": "string", "enum": ids}
        limit = min(12, len(ids) * 2)
        schema = object_schema(claims={**array(object_schema(first_span=allowed, last_span=allowed, citation=STRING)),
                                       "maxItems": limit})
        instruction = (f"Marque até {limit} afirmações factuais explícitas, em ordem. Indique apenas o menor intervalo de "
                       "IDs em first_span e last_span e, em citation, o marcador bibliográfico literal ou string vazia. "
                       "Use o mesmo ID em ambos para afirmações em um único span. Ignore títulos e hipóteses sem resultado. "
                       "Se não houver afirmações verificáveis, devolva claims vazio.")
        raw = anchors if anchors is not None and not part.get("retry_extraction") else invoke("claims", instruction, payload, schema)
        if not isinstance(raw.get("claims"), list) and raw.get("error") not in {"recusa_modelo", "falha_modelo_truncado"}:
            events[raw.get("error", "schema_invalido")] += 1
            raw = invoke("claims", instruction + f" Devolva apenas um objeto JSON. Os IDs válidos são {', '.join(ids)}.",
                         payload, schema)
        if raw.get("error") == "falha_modelo_truncado" and len(ids) > 1:
            events["falha_modelo_truncado"] += 1
            middle = len(ids) // 2
            first, first_errors = window(ids[:middle])
            last, last_errors = window(ids[middle:])
            return first + last, {**first_errors, **last_errors}
        if not isinstance(raw.get("claims"), list):
            issue = raw.get("error", "falha_modelo_json")
            events[issue] += 1
            return [], dict.fromkeys(ids, issue)

        selected = []
        rejected = {}
        for item in raw["claims"][:limit]:
            if not isinstance(item, dict):
                events["schema_invalido"] += 1
                rejected[None] = "falha_modelo_json"
                continue
            first, last = span_id(item.get("first_span")), span_id(item.get("last_span"))
            if first not in ids or last not in ids:
                hint = first if first in ids else last if last in ids else None
                rejected[hint] = "span_invalido"
                LOG.info("Claim anchor %s", dump({"run_id": run["id"], "page": part["page"], "step": "claims",
                                                   "code": "span_invalido", "received": [first, last], "valid": ids}))
                continue
            first, last = sorted((first, last), key=int)
            citation = item.get("citation")
            claim = item.get("claim")
            if not allow_rewrite:
                claim = text[spans[first][0]:spans[last][1]]
            elif "claim" in item and (not isinstance(claim, str) or not claim.strip()):
                rejected[first] = "claim_vazio"
                continue
            selected.append({"first": first, "last": last, "citation": citation if isinstance(citation, str) else "",
                             "claim": claim.strip() if isinstance(claim, str) else ""})
        rewrite = [{"id": str(index), "quote": text[spans[item["first"]][0]:spans[item["last"]][1]],
                    # The preceding sentence resolves pronouns such as "Isso" or "esse efeito".
                    "previous": text[spans[str(int(item["first"]) - 1)][0]:spans[str(int(item["first"]) - 1)][1]]
                    if str(int(item["first"]) - 1) in spans else ""}
                   for index, item in enumerate(selected) if not item["claim"]]
        if not rejected:
            valid_anchors = [{**{"first_span": item["first"], "last_span": item["last"], "citation": item["citation"]},
                              **({"claim": item["claim"]} if item["claim"] else {})} for item in selected]
            save_response(run["project"], anchors_key, {"claims": valid_anchors})
        if rewrite:
            keys = [item["id"] for item in rewrite]
            schema = object_schema(claims={**array(object_schema(id={"type": "string", "enum": keys}, claim=STRING)),
                                           "maxItems": limit})
            rewritten = invoke("rewrite_claims", "Reescreva cada afirmação explícita em uma frase fiel, autocontida e verificável. "
                               "Preserve números, termos, condições e modalidade. Use previous apenas para substituir "
                               "pronomes e referências vagas pelo termo a que se referem. Use o ID recebido. "
                               "Separe proposições independentes em itens com o mesmo ID.", {"anchors": rewrite}, schema)
            summaries = {}
            if isinstance(rewritten.get("claims"), list):
                for item in rewritten["claims"][:limit]:
                    if not isinstance(item, dict):
                        continue
                    index, summary = span_id(item.get("id")), item.get("claim")
                    if index in keys and isinstance(summary, str) and summary.strip():
                        summaries.setdefault(index, []).append(summary.strip())
            grounded = []
            for index, item in enumerate(selected):
                original = text[spans[item["first"]][0]:spans[item["last"]][1]]
                explicit = [item["claim"]] if item["claim"] else summaries.get(str(index), [])
                issue = None if explicit else rewritten.get("error", "claim_vazio")
                # The validated coordinates remain useful even if the rewrite is interrupted.
                grounded.extend({**item, "claim": value, "issue": issue} for value in (explicit or [original]))
            selected = grounded
        covered = {label for item in selected for label in ids if int(item["first"]) <= int(label) <= int(item["last"])}
        errors = {label: issue for label, issue in rejected.items() if label is not None}
        if None in rejected:
            errors.update(dict.fromkeys([label for label in ids if label not in covered] or ids, rejected[None]))
        if not errors and not any(item.get("issue") for item in selected):
            save_response(run["project"], key, selected)
        return selected, errors

    for start in range(0, len(active), WINDOW - 1):
        ids = active[start:start + WINDOW]
        selected, errors = window(ids)
        failed.update(errors)
        for item in selected:
            first, last = spans[item["first"]][0], spans[item["last"]][1]
            labels = [label for label in spans if int(item["first"]) <= int(label) <= int(item["last"])]
            extra = {"extraction_issue": item["issue"], "extraction_status": "trecho_original"} if item.get("issue") else {}
            claim = make_claim(run, part, first, last, item["claim"], item["citation"], span_ids=labels, **extra)
            key = first, last, " ".join(item["claim"].casefold().split())
            claims[key] = claim
        if start + WINDOW >= len(active):
            break
    if not failed and not events:
        return list(claims.values())
    events.update(failed.values())
    LOG.info("Extraction %s", dump({"run_id": run["id"], "page": part["page"], "step": "claims",
                                     "spans": len(spans), "issues": dict(events), "valid_claims": len(claims)}))
    if not failed:
        return list(claims.values())

    groups = []
    for label in spans:
        if label not in failed:
            continue
        issue = failed[label]
        if groups and groups[-1][0] == issue and int(groups[-1][1][-1]) + 1 == int(label):
            groups[-1][1].append(label)
        else:
            groups.append((issue, [label]))
    recovered = []
    for issue, labels in groups:
        first, last = spans[labels[0]][0], spans[labels[-1]][1]
        status = "localizacao_nao_confirmada"
        if not claims and run["scope"].get("mode") == "deep" and not part["review"] and issue != "recusa_modelo":
            status = "trecho_original"
        title = text[first:last] if status == "trecho_original" else "Conferir afirmações neste trecho"
        claim = make_claim(run, part, first, last, title, span_ids=labels, extraction_issue=issue, extraction_status=status)
        if status == "localizacao_nao_confirmada":
            explanation = EXTRACTION_MESSAGES["extracao_pdf_revisao" if part["review"] else issue]
            claim = indeterminate(claim, explanation, "localizacao_nao_confirmada")
            claim["recommendation"] = "Reprocesse este trecho ou revise a extração do original."
        recovered.append(claim)
    return [*claims.values(), *recovered]

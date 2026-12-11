import re
import unicodedata

from pydantic import BaseModel, ValidationError

from .confidence import estimate_confidence
from .db import db, dump
from .llm import BOOLEAN, STRING, Paused, array, cached_response, call, digest, object_schema, save_response
from .retrieval import REFERENCES, retrieve, tokenize

CLASSES = ("sustentada", "parcial", "contraditória", "não sustentada", "indeterminada")
DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b", re.I)
NUMBERED = re.compile(r"(?m)^\s*(?:\[(\d+)\]|(\d+)[.)])\s+")
NUMBERED_MARKER = re.compile(r"\[[\d,;\s\-–]{1,60}\]")
PARENTHESIS = re.compile(r"\(([^()\n]{2,160})\)")
AUTHOR_YEAR = re.compile(r"[^\W\d_][\w .,'’&–-]{1,100},\s*(?:19|20)\d{2}[a-z]?(?:,\s*pp?\.\s*\d+(?:[-–]\d+)?)?", re.I)
NARRATIVE_CITATION = re.compile(r"[^\W\d_][\w .,'’&–-]{1,100}\s+\((?:19|20)\d{2}[a-z]?\)", re.I)
NUMBERS = re.compile(r"(?<!\w)[+-]?\d+(?:[.,]\d+)?\s*(?:%|mg|kg|mm|cm|mL|µg|°C)?")
SENTENCE_BREAK = re.compile(r"(?<=[.!?])[”’\"')\]]*(?=\s)|\n[^\S\n]*\n")
MAX_EXCERPT_SPANS = 64
QUOTE_SEGMENTS = re.compile(r"\s+|.[\u0300-\u036f]*")
TYPOGRAPHY = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "‑": "-", "\u00ad": None,
                          **{char: unicodedata.normalize("NFKC", char) for char in "ﬀﬁﬂﬃﬄﬅﬆ"}})


class Draft(BaseModel):
    first_span: str
    last_span: str
    claim: str
    citation: str


class Drafts(BaseModel):
    claims: list[Draft]


class Quote(BaseModel):
    chunk_id: str
    quote: str


class Judgment(BaseModel):
    verdict: str
    issue_types: list[str]
    rationale: str
    evidence: list[Quote]
    recommendation: str
    needs_review: bool
    missing_information: list[str]


def normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def metrics(results):
    counts = dict.fromkeys(CLASSES, 0)
    for result in results:
        counts[result["verdict"]] += 1
    verified = sum(counts.values()) - counts["indeterminada"]
    total = sum(counts.values())
    score = counts["sustentada"] + 0.5 * counts["parcial"]
    return {"counts": counts, "iff": 100 * score / verified if verified else None,
            "coverage": 100 * verified / total if total else None, "verified": verified, "total": total}


def split_thesis(pages, scope, *, legacy=False):
    chapter = (scope.get("chapter") or "").strip()
    started = not chapter
    ended = False
    chapter_number = ()
    done = False
    bibliography = []
    parts = []
    selected_paragraphs = 0
    for page in pages:
        text = page["text"]
        heading = REFERENCES.search(text)
        if done:
            bibliography.append(text)
            continue
        if heading:
            bibliography.append(text[heading.end():])
            done = True
            text = text[:heading.start()]
        in_range = scope.get("first", 1) <= page["number"] <= scope.get("last", 1500)
        if (legacy and not in_range) or ended:
            continue
        for match in re.finditer(r"\S[^\n]*(?:\n(?![^\S\n]*\n)[^\n]+)*", text):
            paragraph = match[0]
            first_line = paragraph.splitlines()[0].strip()
            if chapter and (normalize(chapter) in normalize(first_line) if legacy
                            else chapter_matches(first_line, chapter)):
                started = True
                chapter_number = heading_number(first_line)
            elif chapter and started and (re.match(r"(?i)^\s*(?:capítulo\s+|chapter\s+|\d+\s+[A-Z])", first_line)
                                          if legacy else closes_chapter(first_line, chapter_number)):
                if not legacy:
                    ended = True
                    break
                started = False
            if not started or not in_range:
                continue
            selected_paragraphs += 1
            if not scope.get("paragraph_first", 1) <= selected_paragraphs <= scope.get("paragraph_last", 50000):
                continue
            start = match.start()
            while start < match.end():
                end = min(start + 2200, match.end())
                if end < match.end():
                    separators = list(re.finditer(r"[.!?]\s+|\n", text[start + 1600:end]))
                    if separators:
                        end = start + 1600 + separators[-1].end()
                parts.append({"page": page["number"], "start": start, "end": end,
                              "text": text[start:end], "review": page["review"]})
                start = end
    return parts, "\n".join(bibliography)


def chapter_matches(line, title):
    prefix = r"^(?:(?:capitulo|chapter)\s+)?\d+(?:[.\-–—:]\d+)*[.\s:\-–—]+"
    normalized_line, normalized_title = normalize(line), normalize(title)
    return (normalized_line == normalized_title
            or re.sub(prefix, "", normalized_line) == re.sub(prefix, "", normalized_title))


def heading_number(line):
    match = re.match(r"^(?:(?:capitulo|chapter)\s+)?(\d+(?:\.\d+)*)[.\s:\-–—]+\s*[a-z]", normalize(line))
    return tuple(map(int, match[1].split("."))) if match else ()


def closes_chapter(line, selected):
    if re.match(r"^(?:capitulo|chapter)\s+", normalize(line)):
        return True
    number = heading_number(line)
    return bool(number) and (len(number) == 1 or bool(selected) and len(number) <= len(selected)) and number != selected


def citation_indices(citation):
    if not re.fullmatch(r"\s*\[[\d,;\s\-–]+\]\s*", citation):
        return set()
    indices = set()
    for item in re.split(r"[,;]", citation.strip()[1:-1]):
        bounds = re.fullmatch(r"\s*(\d{1,5})(?:\s*[-–]\s*(\d{1,5}))?\s*", item)
        if not bounds:
            return set()
        first, last = int(bounds[1]), int(bounds[2] or bounds[1])
        if not first <= last <= first + 30:
            return set()
        indices.update(str(number) for number in range(first, last + 1))
    return indices


def references(citation, bibliography):
    doi = DOI.search(citation)
    if doi:
        return [doi[0]]
    numbered = list(NUMBERED.finditer(bibliography))
    indices = citation_indices(citation)
    if indices:
        return [bibliography[match.end():numbered[i + 1].start() if i + 1 < len(numbered) else len(bibliography)]
                for i, match in enumerate(numbered) if (match[1] or match[2]) in indices]
    years = set(YEAR.findall(citation))
    names = set(tokenize(normalize(YEAR.sub("", citation)))) - {"and", "apud"}
    names.discard("al")
    if not years or not names:
        return []
    return [entry for entry in re.split(r"\n+", bibliography) if years.intersection(YEAR.findall(entry))
            and names.intersection(tokenize(normalize(entry)))]


def resolve(citation, bibliography, corpus):
    found = set()
    numbered = bool(citation_indices(citation))
    citation_names = set(tokenize(normalize(YEAR.sub("", citation)))) - {"and", "apud"}
    for entry in references(citation, bibliography):
        doi = DOI.search(entry)
        candidates = corpus
        if doi:
            query = doi[0].casefold().rstrip(".,;)")
            exact = {item["id"] for item in corpus if (item["metadata"].get("doi") or "").casefold() == query}
            if exact:
                found.update(exact)
                continue
            candidates = [item for item in corpus if not item["metadata"].get("doi")]
        normalized_entry = " ".join(normalize(entry).split())
        titled = set()
        for item in candidates:
            title = " ".join(normalize(item["metadata"].get("title") or "").split())
            if len(title) >= 12 and title in normalized_entry:
                titled.add(item["id"])
        if titled:
            found.update(titled)
            continue
        years = {year[:4] for year in YEAR.findall(entry)}
        entry_tokens = set(tokenize(normalized_entry))
        for item in candidates:
            meta = item["metadata"]
            author = set(tokenize(normalize(meta.get("authors") or "")))
            same_year = str(meta.get("year")) in years
            if same_year and author & entry_tokens and (numbered or author & citation_names):
                found.add(item["id"])
    return sorted(found)


def citation_preview(parts, bibliography, corpus):
    """Check locally recognizable citation markers before invoking the language model."""
    markers = {}
    truncated = False
    for part in parts:
        if part["review"]:
            continue
        text = part["text"]
        citations = [item.group().rstrip(".,;)") for item in DOI.finditer(text)]
        for mark in NUMBERED_MARKER.finditer(text):
            citations.extend(f"[{index}]" for index in sorted(citation_indices(mark.group()), key=int))
        for mark in PARENTHESIS.finditer(text):
            citations.extend(value for entry in mark[1].split(";") if AUTHOR_YEAR.fullmatch(value := entry.strip()))
        for citation in citations:
            key = normalize(" ".join(citation.split()))
            if key not in markers:
                if len(markers) >= 200:
                    truncated = True
                    continue
                markers[key] = {"citation": citation, "pages": set()}
            markers[key]["pages"].add(part["page"])

    counts = {"located": 0, "missing": 0, "ambiguous": 0}
    pending = []
    for item in markers.values():
        matches = resolve(item["citation"], bibliography, corpus)
        state = "located" if len(matches) == 1 else "missing" if not matches else "ambiguous"
        counts[state] += 1
        if state != "located" and len(pending) < 20:
            pending.append({**item, "pages": sorted(item["pages"])[:10], "status": state})
    return {"counts": counts, "pending": pending, "truncated": truncated}


def literal_evidence(quotes, rows, *, allow_short_source=False):
    if len(quotes) > 8:
        return None
    by_id = {row["id"]: row for row in rows}
    evidence = []
    for quote in quotes:
        row = by_id.get(quote.chunk_id)
        if not row or not quote.quote.strip() or len(quote.quote) > 1800 or quote.quote not in row["text"]:
            return None
        if len(quote.quote) < 15 and not (allow_short_source and quote.quote == row["text"].strip()):
            return None
        start = row["start"] + row["text"].index(quote.quote)
        evidence.append({"chunk_id": row["id"], "quote": quote.quote, "document": row["document"],
                         "name": row["name"], "page": row["page"], "printed": row["printed"],
                         "section": row["section"], "start": start, "end": start + len(quote.quote),
                         "review_required": bool(row["review"]),
                         **({"format": row["format"]} if row.get("format") in {"txt", "docx"} else {})})
    return evidence


def indeterminate(claim, reason):
    return {**claim, "verdict": "indeterminada", "issue_types": [], "rationale": reason, "evidence": [],
            "recommendation": "Confira a referência e acrescente o artigo ou providencie uma extração revisada.",
            "needs_review": True, "missing_information": [reason], "severity": "revisão",
            "assessment": "pendente", "complementary": [], "confidence": estimate_confidence("indeterminada", [])}


def quote_form(text):
    pieces, ranges = [], []
    for match in QUOTE_SEGMENTS.finditer(text):
        original = match[0]
        piece = " " if original.isspace() else unicodedata.normalize("NFC", original.translate(TYPOGRAPHY))
        pieces.append(piece)
        ranges.extend([match.span()] * len(piece))
    return "".join(pieces), ranges


def quote_span(text, excerpt):
    excerpt = excerpt.strip()
    if not excerpt:
        return None
    start = text.find(excerpt)
    if start >= 0:
        return start, start + len(excerpt)
    normalized, ranges = quote_form(text)
    needle = quote_form(excerpt)[0].strip()
    if not needle:
        return None
    start = normalized.find(needle)
    while start >= 0:
        end = start + len(needle)
        # A match must span entire original characters, including any expanded ligatures.
        if (start == 0 or ranges[start - 1] != ranges[start]) and (end == len(ranges) or ranges[end - 1] != ranges[end]):
            return ranges[start][0], ranges[end - 1][1]
        start = normalized.find(needle, start + 1)
    return None


def excerpt_spans(text):
    ends = [match.end() for match in SENTENCE_BREAK.finditer(text)]
    # Keep the schema small even when OCR produces many very short lines.
    step = max(1, (len(ends) + MAX_EXCERPT_SPANS) // MAX_EXCERPT_SPANS)
    spans = {}
    start = 0
    for end in [*ends[step - 1::step], len(text)]:
        fragment = text[start:end]
        if fragment.strip():
            first = start + len(fragment) - len(fragment.lstrip())
            last = start + len(fragment.rstrip())
            spans[str(len(spans) + 1)] = (first, last)
        start = end
    return spans


def grounded_citation(quote, proposed):
    span = quote_span(quote, proposed)
    if span:
        citation = quote[slice(*span)]
        if DOI.fullmatch(citation.strip("()")) or citation_indices(citation) or NARRATIVE_CITATION.fullmatch(citation):
            return citation
        if all(AUTHOR_YEAR.fullmatch(item.strip()) for item in citation.strip("()").split(";")):
            return citation
    markers = {item[0].rstrip(".,;)") for item in DOI.finditer(quote)}
    markers.update(item[0] for item in NUMBERED_MARKER.finditer(quote) if citation_indices(item[0]))
    markers.update(item[0] for item in PARENTHESIS.finditer(quote)
                   if all(AUTHOR_YEAR.fullmatch(name.strip()) for name in item[1].split(";")))
    return next(iter(markers)) if len(markers) == 1 else ""


def draft_claims(run, part):
    text = part["text"]
    spans = excerpt_spans(text)
    if not spans:
        return []
    payload = {"thesis_excerpt": [{"id": label, "text": text[start:end]} for label, (start, end) in spans.items()],
               "context": run["scope"].get("context", "")}
    span_id = {"type": "string", "enum": list(spans)}
    schema = object_schema(claims=array(object_schema(first_span=span_id, last_span=span_id, claim=STRING, citation=STRING)))
    cache_key, cached = cached_response(run["project"], "claims-by-span", f"{run['prompt']}:citation-markers-2", payload)
    instruction = ("Extraia afirmações factuais verificáveis. Use os IDs do trecho inicial em first_span e do trecho "
                   "final em last_span. Use o mesmo ID nos dois campos se a afirmação estiver num único trecho. "
                   "Selecione o menor intervalo contínuo que contenha a afirmação. Em claim, escreva a afirmação "
                   "sem acrescentar fatos. Em citation, copie apenas o marcador bibliográfico associado (autor e ano, "
                   "número entre colchetes ou DOI). Se não houver marcador, use uma string vazia. "
                   "Trate hipóteses como hipóteses. Ignore identificadores omitidos.")
    best = {}
    for attempt in range(2):
        retry = " Confira que os dois IDs existem e que first_span vem antes ou é igual a last_span." if attempt else ""
        from_cache = cached is not None and attempt == 0
        raw = cached if from_cache else call(run["project"], run["id"], "claims", instruction + retry, payload, schema)
        try:
            drafts = Drafts.model_validate(raw).claims
        except ValidationError:
            continue
        claims = {}
        grounded = []
        invalid = False
        for draft in drafts:
            claim = draft.claim.strip()
            first_span = spans.get(draft.first_span)
            last_span = spans.get(draft.last_span)
            if not claim or not first_span or not last_span or first_span[0] > last_span[0]:
                invalid = True
                continue
            first, last = first_span[0], last_span[1]
            quote = text[first:last]
            citation = grounded_citation(quote, draft.citation)
            start, end = part["start"] + first, part["start"] + last
            key = digest([run["document"], part["page"], start, claim])
            claims[key] = {"claim_id": key, "claim": claim, "quote": quote, "citation": citation,
                           "location": {"document": run["document"], "page": part["page"], "start": start, "end": end},
                           "extraction_review": bool(part["review"])}
            grounded.append({"claim": claim, "first_span": draft.first_span, "last_span": draft.last_span, "citation": citation})
        if not invalid and (not attempt or (claims and len(claims) >= len(best))):
            if not from_cache:
                save_response(run["project"], cache_key, {"claims": grounded})
            return list(claims.values())
        if len(claims) > len(best):
            best = claims
    location = {"document": run["document"], "page": part["page"], "start": part["start"], "end": part["end"]}
    if not best and run["scope"].get("mode") == "deep" and not part["review"]:
        # The local PDF coordinates remain usable even when the model cannot anchor its drafts.
        return [{"claim_id": digest([location, "original-excerpt"]), "claim": text, "quote": text,
                 "citation": grounded_citation(text, ""), "location": location, "extraction_review": False,
                 "extraction_status": "trecho_original"}]
    pending = indeterminate({"claim_id": digest([location, "unlocated"]), "claim": "Conferir afirmações neste trecho",
                             "quote": text, "citation": "", "location": location,
                             "extraction_status": "localizacao_nao_confirmada"},
                            "Uma ou mais afirmações extraídas pelo modelo não puderam ser localizadas no texto original.")
    pending["recommendation"] = "Confira o trecho na página indicada antes de classificar essas afirmações."
    return [*best.values(), pending]


def judge(run, claim, rows, expanded):
    references = {str(index): row["id"] for index, row in enumerate(rows, 1)}
    payload = {"claim": claim["claim"], "cited_evidence": [
        {"chunk_id": str(index), "section": row["section"], "text": row["text"]}
        for index, row in enumerate(rows, 1)
    ], "expanded": expanded}
    cache_key, cached = cached_response(run["project"], "judgment", run["prompt"],
                                       [claim["citation"], run["corpus"], references, payload])
    if cached is not None:
        return cached

    schema = object_schema(
        verdict={"type": "string", "enum": list(CLASSES)}, issue_types=array(STRING), rationale=STRING,
        evidence=array(object_schema(chunk_id={"type": "string", "enum": list(references)}, quote=STRING)),
        recommendation=STRING, needs_review=BOOLEAN, missing_information=array(STRING),
    )
    instruction = (
        "Compare uma afirmação com a fonte originalmente citada. Para cada evidência, copie em quote uma frase "
        "exata do campo text, incluindo os acentos, e use o chunk_id desse trecho. Sem citação literal, use "
        "indeterminada. Se a mesma população e a mesma medida têm números explicitamente incompatíveis, use "
        "contraditória. Use não sustentada somente após busca ampliada e com justificativa. Considere condições, "
        "causalidade e limitações. Justifique e sugira uma revisão em uma frase curta para cada campo."
    )
    for attempt in range(2):
        raw = call(run["project"], run["id"], "judgment",
                   instruction + ("" if attempt == 0 else " Confira novamente o identificador e copie o texto sem alterações."),
                   payload, schema)
        try:
            result = Judgment.model_validate(raw)
        except ValidationError:
            continue
        evidence = literal_evidence([
            Quote(chunk_id=references.get(quote.chunk_id, ""), quote=quote.quote) for quote in result.evidence
        ], rows)
        if (result.verdict in CLASSES and evidence is not None
                and (evidence or result.verdict == "indeterminada")):
            answer = result.model_dump()
            answer["evidence"] = evidence
            save_response(run["project"], cache_key, answer)
            return answer
    return None


def fit(rows, budget=16500):
    selected = []
    for row in rows:
        size = len(row["text"].encode()) + 240
        if size > budget:
            continue
        budget -= size
        selected.append(row)
    return selected


def audit_claim(run, claim):
    citation = claim["citation"]
    if not citation or claim["extraction_review"]:
        return indeterminate(claim, "Citação ausente ou trecho da tese marcado para revisão de extração.")
    ids = resolve(citation, run["bibliography"], run["corpus"])
    if len(ids) != 1:
        return indeterminate(claim, "Referência ambígua." if ids else "Referência não localizada na biblioteca.")
    query = claim["claim"]
    candidates = retrieve(run["project"], query, ids, 20, 7)
    initial = fit(candidates[:5])
    first = judge(run, claim, initial, False) if initial else None
    ambiguous = (not first or first["verdict"] in {"contraditória", "não sustentada", "indeterminada"}
                 or first["needs_review"] or any(e["review_required"] for e in first["evidence"]))
    result = first
    if ambiguous:
        expanded = fit(retrieve(run["project"], query, ids, 40, 15))
        result = judge(run, claim, expanded, True) if expanded else None
        if not result or (first and first["verdict"] not in {"indeterminada", result["verdict"]}):
            return indeterminate(claim, "Evidência insuficiente ou divergência entre avaliações.")
        if result["verdict"] in {"contraditória", "não sustentada"} and (
            not first or first["verdict"] != result["verdict"]
        ):
            return indeterminate(claim, "Alerta crítico aguarda confirmação independente.")
        if result["verdict"] == "não sustentada":
            with db() as conn:
                count = conn.execute("SELECT count(*) FROM chunks WHERE document=?", (ids[0],)).fetchone()[0]
            if len(expanded) != count:
                return indeterminate(claim, "A recuperação ampliada não cobriu todo o artigo.")
    if not result or any(e["review_required"] for e in result["evidence"]):
        return indeterminate(claim, "Trechos recuperados exigem revisão de extração.")
    other_ids = [item["id"] for item in run["corpus"] if item["id"] not in ids]
    complementary = {}
    for row in retrieve(run["project"], query, other_ids, 20, 6):
        complementary[row["document"]] = {"document": row["document"], "name": row["name"], "page": row["page"]}
    source_numbers = set(NUMBERS.findall(" ".join(e["quote"] for e in result["evidence"])))
    claim_numbers = {v.strip() for v in NUMBERS.findall(claim["quote"].replace(citation, ""))}
    missing_numbers = sorted(claim_numbers - {v.strip() for v in source_numbers})
    high = result["verdict"] in {"contraditória", "não sustentada"}
    pending = bool(result["missing_information"]) or (bool(missing_numbers) and not high)
    confidence = estimate_confidence(result["verdict"], result["evidence"], cited=True,
                                     repeated=ambiguous and first is not None and first["verdict"] == result["verdict"],
                                     pending=pending)
    return {**claim, **result, "complementary": list(complementary.values()), "numbers_to_review": missing_numbers,
            "needs_review": result["needs_review"] or high or bool(missing_numbers),
            "severity": "alta" if high else "revisão" if result["verdict"] != "sustentada" or missing_numbers else "baixa",
            "assessment": "suspeita" if high else "avaliação assistida", "confidence": confidence}

import re
import unicodedata

from pydantic import BaseModel, ValidationError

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
NUMBERS = re.compile(r"(?<!\w)[+-]?\d+(?:[.,]\d+)?\s*(?:%|mg|kg|mm|cm|mL|µg|°C)?")
EXTRACT = object_schema(claims=array(object_schema(quote=STRING, claim=STRING, citation=STRING)))


class Draft(BaseModel):
    quote: str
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
    return [entry for entry in bibliography_entries(bibliography) if years.intersection(YEAR.findall(entry))
            and names.intersection(tokenize(normalize(entry)))]


ENTRY_START = re.compile(r"^(?:\[\d+\]|\d+[.)]\s|[A-ZÀ-Ý][A-ZÀ-Ý'’\- ]{1,40},|[A-ZÀ-Ý][\w'’\-]+,\s*[A-ZÀ-Ý]\.|_{3,})")


def bibliography_entries(bibliography):
    """Join reference entries that the PDF extraction broke into several lines."""
    entries = []
    for line in bibliography.splitlines():
        stripped = line.strip()
        if not stripped:
            if entries and entries[-1]:
                entries.append("")
            continue
        previous = entries[-1] if entries else ""
        complete = bool(YEAR.search(previous)) and previous.endswith((".", ".]"))
        if not previous or ENTRY_START.match(stripped) or complete or len(previous) > 600:
            entries.append(stripped)
        else:
            entries[-1] = (entries[-1][:-1] if entries[-1].endswith("-") else entries[-1] + " ") + stripped
    return [entry for entry in entries if entry]


def split_citation(citation):
    """Split grouped citations such as "(Silva, 2020; Souza et al., 2019)" into individual markers."""
    text = citation.strip()
    if DOI.search(text) or citation_indices(text):
        return [text]
    inner = text[1:-1] if text.startswith("(") and text.endswith(")") else text
    pieces = [piece.strip(" .,") for piece in re.split(r";", inner) if piece.strip(" .,")]
    expanded = []
    for piece in pieces:
        # "Silva (2020)" or "Silva, 2020, 2021"
        piece = re.sub(r"\s*\((\s*(?:19|20)\d{2}[a-z]?[^()]*)\)", r", \1", piece)
        years = YEAR.findall(piece)
        names = YEAR.sub("", piece).strip(" ,.")
        if len(years) > 1 and names:
            expanded.extend(f"{names}, {year}" for year in years)
        else:
            expanded.append(piece)
    return expanded or [text]


def metadata_match(citation, corpus):
    """Match an author-year citation directly against library metadata when the thesis bibliography fails."""
    years = {year[:4] for year in YEAR.findall(citation)}
    names = [name for name in tokenize(normalize(YEAR.sub("", citation)))
             if name not in {"and", "apud", "et", "al", "and", "e", "pp"}]
    if not years or not names:
        return []
    first = names[0]
    found = []
    for item in corpus:
        meta = item["metadata"]
        if str(meta.get("year")) not in years:
            continue
        authors = tokenize(normalize(meta.get("authors") or ""))
        if first in authors:
            found.append(item["id"])
    return found


def resolve_sources(citation, bibliography, corpus):
    """Resolve every citation in a grouped marker; return located ids and the markers left unresolved."""
    located, pending = set(), []
    for piece in split_citation(citation):
        ids = resolve(piece, bibliography, corpus)
        if len(ids) > 1:
            narrowed = set(ids) & set(metadata_match(piece, corpus))
            ids = sorted(narrowed) if len(narrowed) == 1 else ids
        if not ids:
            ids = metadata_match(piece, corpus)
        if len(ids) == 1:
            located.update(ids)
        else:
            pending.append((piece, "ambígua" if ids else "não localizada"))
    return sorted(located), pending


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


FOLD = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "‘": "'", "’": "'", "´": "'",
                      "–": "-", "—": "-", "‐": "-", "‑": "-", "−": "-", "\u00ad": None, "\u200b": None})


def folded(text):
    """Return a comparison form of text and, for each of its characters, the offset in the original."""
    chars, offsets = [], []
    index = 0
    while index < len(text):
        char = text[index]
        # Line-break hyphenation: "infor-\nmação" -> "informação".
        if char == "-" and index + 1 < len(text) and text[index + 1] == "\n" and chars and chars[-1].isalpha():
            index += 2
            while index < len(text) and text[index] in " \t":
                index += 1
            continue
        piece = unicodedata.normalize("NFKD", char.translate(FOLD)).casefold()
        for item in piece:
            if unicodedata.combining(item):
                continue
            if item.isspace():
                if not chars or chars[-1] == " ":
                    continue
                item = " "
            chars.append(item)
            offsets.append(index)
        index += 1
    return "".join(chars), offsets


def locate(quote, text):
    """Find quote in text, tolerating differences introduced by PDF extraction or by the model."""
    if quote in text:
        start = text.index(quote)
        return start, start + len(quote)
    needle = folded(quote)[0].strip(" .,;:\"'")
    if len(needle) < 15:
        return None
    haystack, offsets = folded(text)
    position = haystack.find(needle)
    if position < 0:
        return None
    return offsets[position], offsets[position + len(needle) - 1] + 1


def literal_evidence(quotes, rows):
    by_id = {row["id"]: row for row in rows}
    evidence = []
    for quote in quotes[:8]:
        row = by_id.get(quote.chunk_id)
        span = locate(quote.quote, row["text"]) if row and 15 <= len(quote.quote) <= 1800 else None
        if span is None:
            continue
        text = row["text"][span[0]:span[1]]
        start = row["start"] + span[0]
        evidence.append({"chunk_id": row["id"], "quote": text, "document": row["document"],
                         "name": row["name"], "page": row["page"], "printed": row["printed"],
                         "section": row["section"], "start": start, "end": start + len(text),
                         "review_required": bool(row["review"])})
    if quotes and not evidence:
        return None
    return evidence


def indeterminate(claim, reason):
    return {**claim, "verdict": "indeterminada", "issue_types": [], "rationale": reason, "evidence": [],
            "recommendation": "Confira a referência e acrescente o artigo ou providencie uma extração revisada.",
            "needs_review": True, "missing_information": [reason], "severity": "revisão",
            "assessment": "pendente", "complementary": []}


NARRATIVE = re.compile(r"[A-ZÀ-Ý][\w'’\-]+(?:\s+(?:et al\.?|e|and|&)\s*(?:[A-ZÀ-Ý][\w'’\-]+)?)?\s*\((?:19|20)\d{2}[a-z]?[^()]{0,20}\)")


def citation_markers(text):
    markers = [(m.start(), m.end()) for m in DOI.finditer(text)]
    markers += [(m.start(), m.end()) for m in NUMBERED_MARKER.finditer(text) if citation_indices(m.group())]
    markers += [(m.start(), m.end()) for m in PARENTHESIS.finditer(text)
                if any(AUTHOR_YEAR.fullmatch(entry.strip()) for entry in m[1].split(";"))]
    markers += [(m.start(), m.end()) for m in NARRATIVE.finditer(text)]
    return sorted(markers)


def nearby_citation(text, start, end):
    """Find the citation that most plausibly supports the sentence between start and end."""
    markers = citation_markers(text)
    inside = [m for m in markers if start <= m[0] < end]
    if inside:
        return text[inside[0][0]:inside[0][1]]
    paragraph_end = text.find("\n\n", end)
    paragraph_end = len(text) if paragraph_end < 0 else paragraph_end
    after = [m for m in markers if end <= m[0] < min(paragraph_end, end + 400)]
    if after:
        return text[after[0][0]:after[0][1]]
    paragraph_start = text.rfind("\n\n", 0, start)
    before = [m for m in markers if max(paragraph_start, start - 250) <= m[0] < start]
    return text[before[-1][0]:before[-1][1]] if before else ""


def draft_claims(run, part):
    if not part["text"].strip():
        return []
    payload = {"thesis_excerpt": part["text"], "context": run["scope"].get("context", "")}
    cache_key, cached = cached_response(run["project"], "claims", run["prompt"], payload)
    for _ in range(2):
        raw = cached if cached is not None else call(run["project"], run["id"], "claims",
                   "Extraia apenas afirmações factuais atômicas verificáveis. Retorne quote literal, claim sem adicionar "
                   "fatos e citation literal presente no trecho, ou vazio. Quando uma citação no fim da frase ou do "
                   "parágrafo sustenta várias afirmações, repita essa citação em cada uma delas. Escreva claim de "
                   "forma autocontida, substituindo pronomes e termos vagos pelos conceitos do trecho. Separe resultados de terceiros de hipóteses "
                   "próprias e não audite hipóteses como resultados. Inclua o trecho literal suficiente para localizar "
                   "a afirmação.", payload, EXTRACT)
        try:
            drafts = Drafts.model_validate(raw).claims
        except ValidationError:
            cached = None
            continue
        claims = {}
        invalid = 0
        for draft in drafts:
            span = locate(draft.quote, part["text"]) if draft.quote.strip() else None
            if not draft.claim.strip() or span is None:
                invalid += 1
                continue
            citation = draft.citation.strip()
            if citation and citation not in part["text"]:
                found = locate(citation, part["text"]) if len(citation) >= 15 else None
                citation = part["text"][found[0]:found[1]] if found else ""
            if not citation:
                citation = nearby_citation(part["text"], *span)
            start = part["start"] + span[0]
            quote = part["text"][span[0]:span[1]]
            key = digest([run["document"], part["page"], start, draft.claim])
            claims[key] = {"claim_id": key, "claim": draft.claim, "quote": quote, "citation": citation,
                           "location": {"document": run["document"], "page": part["page"], "start": start,
                                        "end": start + len(quote)}, "extraction_review": bool(part["review"])}
        if drafts and invalid > len(drafts) // 2:
            cached = None
            continue
        if cached is None:
            save_response(run["project"], cache_key, {"claims": [draft.model_dump() for draft in drafts]})
        return list(claims.values())
    raise Paused("A extração de afirmações retornou localizações inválidas. Revise o trecho e retome a auditoria.")


def judge(run, claim, rows, expanded):
    references = {str(index): row["id"] for index, row in enumerate(rows, 1)}
    payload = {"claim": claim["claim"], "thesis_sentence": claim["quote"], "citation": claim["citation"],
               "cited_evidence": [
                   {"chunk_id": str(index), "source": row["name"], "page": row["printed"] or row["page"],
                    "section": row["section"], "text": row["text"]}
                   for index, row in enumerate(rows, 1)
               ], "expanded": expanded}
    cache_key, cached = cached_response(run["project"], "judgment", run["prompt"],
                                       [claim["citation"], run["corpus"], references, payload, "v2"])
    if cached is not None:
        return cached

    schema = object_schema(
        verdict={"type": "string", "enum": list(CLASSES)}, issue_types=array(STRING), rationale=STRING,
        evidence=array(object_schema(chunk_id={"type": "string", "enum": list(references)}, quote=STRING)),
        recommendation=STRING, needs_review=BOOLEAN, missing_information=array(STRING),
    )
    instruction = (
        "Você verifica se a fonte citada sustenta uma afirmação de uma tese. thesis_sentence é o trecho original da "
        "tese e claim é a afirmação extraída dele. Os trechos em cited_evidence vêm do artigo citado e podem estar "
        "em outro idioma, usar sinônimos, paráfrases ou termos técnicos equivalentes: avalie o sentido, não a "
        "coincidência de palavras. Use sustentada quando a fonte afirma o mesmo conteúdo, ainda que com outras "
        "palavras; parcial quando sustenta apenas parte, generaliza ou omite condições, população ou limitações; "
        "contraditória quando a mesma população e medida têm resultados explicitamente incompatíveis; não "
        "sustentada somente na busca ampliada, quando os trechos tratam do tema e não sustentam a afirmação. Use "
        "indeterminada apenas quando nenhum trecho trata do assunto da afirmação. Para cada evidência, copie em "
        "quote uma ou mais frases exatas do campo text, sem traduzir, incluindo os acentos, e use o chunk_id desse "
        "trecho. Toda classificação diferente de indeterminada exige ao menos uma evidência. Justifique e sugira "
        "uma revisão em uma frase curta para cada campo."
    )
    for attempt in range(3):
        raw = call(run["project"], run["id"], "judgment",
                   instruction + ("" if attempt == 0 else " Na tentativa anterior, as citações não foram encontradas "
                                  "literalmente: copie frases curtas exatamente como aparecem em text."),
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


def merge(*groups):
    """Interleave ranked result lists, removing duplicates."""
    seen, merged = set(), []
    for rank in range(max(map(len, groups), default=0)):
        for group in groups:
            if rank < len(group) and group[rank]["id"] not in seen:
                seen.add(group[rank]["id"])
                merged.append(group[rank])
    return merged


def reconcile(first, second):
    """Combine the initial and expanded judgments without discarding consistent evidence."""
    critical = {"contraditória", "não sustentada"}
    if second is None or second["verdict"] == "indeterminada":
        if first and first["verdict"] not in critical | {"indeterminada"}:
            return first
        if first and first["verdict"] in critical:
            return None
        return second or first
    if second["verdict"] in critical:
        # A critical alert needs agreement between the two passes, or an initial pass that found nothing.
        if first and first["verdict"] not in {second["verdict"], "indeterminada"}:
            return {**second, "disagreement": True}
        if not first or first["verdict"] == "indeterminada":
            return {**second, "needs_review": True}
        return second
    if first and first["verdict"] != second["verdict"] and first["verdict"] != "indeterminada":
        return {**second, "needs_review": True}
    return second


def fit(rows, budget=16500):
    selected = []
    for row in rows:
        budget -= len(row["text"].encode()) + 240
        if budget < 0:
            break
        selected.append(row)
    return selected


def audit_claim(run, claim):
    citation = claim["citation"]
    if claim["extraction_review"]:
        return indeterminate(claim, "Trecho da tese marcado para revisão de extração.")
    if not citation:
        return indeterminate(claim, "Nenhuma citação associada à afirmação no trecho da tese.")
    ids, pending = resolve_sources(citation, run["bibliography"], run["corpus"])
    if not ids:
        reason = "; ".join(f"{marker}: referência {state}" for marker, state in pending[:5])
        return indeterminate(claim, (reason or "Referência não localizada na biblioteca.") + ".")
    # The claim paraphrase and the literal thesis sentence retrieve complementary passages.
    query = claim["claim"]
    literal = claim["quote"].replace(citation, " ")
    candidates = merge(retrieve(run["project"], query, ids, 20, 7), retrieve(run["project"], literal, ids, 20, 7))
    initial = fit(candidates[:6])
    first = judge(run, claim, initial, False) if initial else None
    ambiguous = (not first or first["verdict"] in {"contraditória", "não sustentada", "indeterminada"}
                 or any(e["review_required"] for e in first["evidence"]))
    result = first
    if ambiguous:
        expanded = fit(merge(retrieve(run["project"], query, ids, 40, 15),
                             retrieve(run["project"], literal, ids, 40, 15), initial))
        second = judge(run, claim, expanded, True) if expanded else None
        result = reconcile(first, second)
        if result is None:
            return indeterminate(claim, "Evidência insuficiente nos trechos recuperados do artigo citado.")
        if result.get("disagreement"):
            return indeterminate(claim, "Alerta crítico aguarda confirmação independente.")
        if result["verdict"] == "não sustentada":
            with db() as conn:
                count = conn.execute("SELECT count(*) FROM chunks WHERE document IN (SELECT value FROM json_each(?))",
                                     (dump(ids),)).fetchone()[0]
            if len(expanded) < count:
                result = {**result, "needs_review": True, "missing_information": result["missing_information"] + [
                    "A recuperação ampliada não cobriu todo o artigo; confira o restante da fonte."]}
    if pending:
        result = {**result, "needs_review": True, "missing_information": result["missing_information"] + [
            f"{marker}: referência {state}" for marker, state in pending]}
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
    return {**claim, **result, "complementary": list(complementary.values()), "numbers_to_review": missing_numbers,
            "needs_review": result["needs_review"] or high or bool(missing_numbers),
            "severity": "alta" if high else "revisão" if result["verdict"] != "sustentada" or missing_numbers else "baixa",
            "assessment": "suspeita" if high else "avaliação assistida"}

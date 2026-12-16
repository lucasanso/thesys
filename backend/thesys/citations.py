import re
from difflib import SequenceMatcher

from .evidence import normalize, quote_span

DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b", re.I)
NUMBERED = re.compile(r"(?m)^\s*(?:\[(\d+)\]|(\d+)[.)])\s+")
NUMBERED_MARKER = re.compile(r"\[[\d,;\s\-–]{1,60}\]")
PARENTHESIS = re.compile(r"\(([^()\n]{2,160})\)")
AUTHOR_YEAR = re.compile(r"[^\W\d_][\w .,'’&–-]{1,100},\s*(?:19|20)\d{2}[a-z]?(?:,\s*pp?\.\s*\d+(?:[-–]\d+)?)?", re.I)
NARRATIVE_CITATION = re.compile(r"[^\W\d_][\w .,'’&–-]{1,100}\s+\((?:19|20)\d{2}[a-z]?\)", re.I)
NARRATIVE_MARKER = re.compile(
    r"\b[A-ZÀ-Ý][^\W\d_]+(?:[-'’][^\W\d_]+)*(?:\s+(?:(?:da|das|de|do|dos|e|and|&|apud)\s+)?"
    r"[A-ZÀ-Ý][^\W\d_]+){0,3}(?:\s+et\s+al\.?)?\s*\((?:19|20)\d{2}[a-z]?\)", re.UNICODE)
LINKING_NAMES = {"and", "apud", "al", "et", "junior", "neto", "filho"}
INSTITUTIONS = {
    "opas": ("opas", "paho", "organização pan-americana da saúde", "organização pan-americana de saúde",
             "pan american health organization", "organización panamericana de la salud"),
    "oms": ("oms", "who", "organização mundial da saúde", "organização mundial de saúde",
            "world health organization", "organización mundial de la salud"),
    "ms": ("ms", "ministério da saúde", "brasil ministério da saúde", "ministry of health"),
}
INSTITUTION_PATTERNS = {
    canonical: re.compile(r"\b(?:" + "|".join(re.escape(" ".join(re.findall(r"\w+", normalize(alias))))
        for alias in sorted(aliases, key=len, reverse=True)) + r")\b")
    for canonical, aliases in INSTITUTIONS.items()
}
DEFAULT_INHERITANCE_PARAGRAPHS = 3
CITATION_ORIGINS = {
    "explicita": "Citação explícita",
    "herdada": "Citação herdada",
    "mencao_autoral": "Menção autoral",
    "inferida_rag": "Fonte inferida pela busca",
    "sem_atribuicao": "Sem atribuição",
}
AUTHOR_NAME = r"[A-ZÀ-ÖØ-Þ][^\W\d_]+(?:[-'’][^\W\d_]+)*"
AUTHOR_MENTION = re.compile(
    r"\b(?:(?i:segundo(?:\s+[oa]\s+(?:modelo|teoria|obra|estudo)\s+de)?|conforme|de acordo com|"
    r"(?:a\s+)?(?:teoria|obra|abordagem|conceito|estudo|modelo)\s+de|according to|"
    r"(?:the\s+)?(?:theory|model|work|study)\s+of)\s+)"
    rf"(?P<name>{AUTHOR_NAME}(?:[ \t]+{AUTHOR_NAME}){{0,2}})",
)
ATTRIBUTION_VERB = re.compile(
    rf"\b({AUTHOR_NAME}(?:[ \t]+{AUTHOR_NAME}){{0,2}})\s+"
    r"(?i:propõe|propôs|argumenta|argumentou|afirma|descreve|sugere|proposes|proposed|argues|describes|suggests)\b",
)
ANAPHORA = re.compile(
    r"^(?:esses autores|estes autores|os mesmos|ainda segundo|al[eé]m disso,?\s+o estudo|they also|the authors)\b",
    re.I,
)
TITLE_MENTION = re.compile(r'["“«]([^"”»]+)["”»]|\b(?i:na obra|no artigo|no livro|in the (?:article|book))\s+([^,;.!?]+)')
SENTENCE_END = re.compile(r"(?<!\bet al)(?<!\bp)(?<!\bpp)[.!?][”’\"')\]]*\s+|\n[^\S\n]*\n", re.I)


def marker_spans(text):
    """Find literal marker groups in document order, preserving their offsets."""
    markers = [(match.start(), match.end(), match[0]) for match in NARRATIVE_MARKER.finditer(text)]
    markers.extend((match.start(), match.end(), match[0])
                   for match in NUMBERED_MARKER.finditer(text) if citation_indices(match[0]))
    for match in PARENTHESIS.finditer(text):
        if all(AUTHOR_YEAR.fullmatch(secondary(entry)) for entry in match[1].split(";")):
            markers.append((match.start(), match.end(), match[0]))
    for match in DOI.finditer(text):
        if not any(first <= match.start() < last for first, last, _ in markers):
            marker = match[0].rstrip(".,;)")
            markers.append((match.start(), match.start() + len(marker), marker))
    return sorted(markers)


def paragraph_sources(text, offset, page):
    return [{"start": offset + first, "end": offset + last, "page": page, "marker": marker}
            for first, last, marker in marker_spans(text)]


def citation_attribution(part, first, last, proposed="", corpus=()):
    text = part["text"]
    offset = part["start"]
    context = part.get("citation_context", {})
    markers = context.get("markers")
    if markers is None:
        markers = paragraph_sources(text, offset, part["page"])
    next_break = next((match for match in SENTENCE_END.finditer(text, first) if match.end() >= last), None)
    sentence_end = next_break.end() if next_break else len(text)
    literal = grounded_citation(text[first:last], proposed)
    local = [item for item in markers if item["end"] > offset + first
             and item["start"] < offset + sentence_end]
    if literal or local:
        marker = literal or local[0]["marker"]
        return {"citation": marker, "citation_origin": "explicita",
                "citation_reason": "Marcador bibliográfico na mesma frase da afirmação."}
    mention = author_mention(text[first:last], corpus)
    if mention:
        return {"citation": "", "citation_origin": "mencao_autoral", "citation_mention": mention,
                "citation_reason": "Autor ou obra mencionado no trecho, sem marcador bibliográfico."}
    before = [item for item in markers if item["end"] <= offset + first]
    inherited = (before[-1] if before else None) or context.get("previous") or context.get("subsection")
    if inherited:
        reason = ("Marcador anterior no mesmo parágrafo." if before else
                  "O parágrafo começa com uma retomada do parágrafo anterior." if context.get("previous") else
                  "Marcador da fonte única no primeiro parágrafo da subseção.")
        return {"citation": inherited["marker"], "citation_origin": "herdada", "citation_reason": reason,
                "citation_location": {key: inherited[key] for key in ("page", "start", "end")}}
    return {"citation": "", "citation_origin": "sem_atribuicao",
            "citation_reason": "Nenhuma fonte atribuída à afirmação."}


def author_mention(text, corpus):
    match = AUTHOR_MENTION.search(text) or ATTRIBUTION_VERB.search(text)
    if match:
        return match[1]
    titles = {normalized_words(match[1] or match[2]) for match in TITLE_MENTION.finditer(text)}
    if not titles:
        return ""
    for article in corpus:
        title = article.get("metadata", {}).get("title") or ""
        if normalized_words(title) in titles:
            return title
    return ""


def mentioned_sources(mention, corpus):
    words = names_in(mention)
    return [article["id"] for article in corpus
            if normalized_words(mention) == normalized_words(article.get("metadata", {}).get("title") or "")
            or words and words <= names_in(article.get("metadata", {}).get("authors") or "")]


def secondary(citation):
    return re.split(r"\bapud\b", citation, flags=re.I)[-1].strip()


def normalized_words(text):
    return " ".join(re.findall(r"\w+", normalize(text)))


def author_words(text):
    words = normalized_words(text)
    for canonical, pattern in INSTITUTION_PATTERNS.items():
        words = pattern.sub(canonical, words)
    return words


def names_in(text):
    return {word for word in author_words(text).split() if len(word) >= 3 or word in {"ms", "li", "wu", "ma"}} - LINKING_NAMES


def citation_key(citation):
    doi = DOI.search(citation)
    if doi:
        return doi[0].casefold().rstrip(".,;)")
    return author_words(secondary(citation))


def citation_markers(text):
    found = [item[0].rstrip(".,;)") for item in DOI.finditer(text)]
    found.extend(item[0] for item in NUMBERED_MARKER.finditer(text) if citation_indices(item[0]))
    found.extend(item[0] for item in NARRATIVE_MARKER.finditer(text))
    for item in PARENTHESIS.finditer(text):
        entries = item[1].split(";")
        if all(AUTHOR_YEAR.fullmatch(secondary(entry)) for entry in entries):
            found.extend(entry.strip() for entry in entries)
    return list(dict.fromkeys(found))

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
    citation = secondary(citation)
    years = set(YEAR.findall(citation))
    names = names_in(YEAR.sub("", citation))
    if not years or not names:
        return []
    return [entry for entry in bibliography_entries(bibliography) if years.intersection(YEAR.findall(entry))
            and names.intersection(names_in(re.split(YEAR, entry, maxsplit=1)[0]))]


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
            entries[-1] = (previous[:-1] if previous.endswith("-") else previous + " ") + stripped
    return [entry for entry in entries if entry]


def split_citation(citation):
    """Split grouped citations such as "(Silva, 2020; Souza et al., 2019)" into individual markers."""
    text = citation.strip()
    if DOI.search(text) or citation_indices(text):
        return [text]
    inner = text[1:-1] if text.startswith("(") and text.endswith(")") else text
    expanded = []
    for piece in (item.strip(" .,") for item in inner.split(";")):
        if not piece:
            continue
        piece = re.sub(r"\s*\((\s*(?:19|20)\d{2}[a-z]?[^()]*)\)", r", \1", piece)
        years = YEAR.findall(piece)
        names = YEAR.sub("", piece).strip(" ,.")
        expanded.extend([f"{names}, {year}" for year in years] if len(years) > 1 and names else [piece])
    return expanded or [text]


def metadata_match(citation, corpus):
    """Match the first cited author and the year directly against library metadata."""
    citation = secondary(citation)
    years = {year[:4] for year in YEAR.findall(citation)}
    names = [word for word in author_words(YEAR.sub("", citation)).split() if word not in LINKING_NAMES | {"e", "pp"}]
    if not years or not names:
        return []
    return [item["id"] for item in corpus if str(item["metadata"].get("year")) in years
            and names[0] in author_words(item["metadata"].get("authors") or "").split()]


def resolve_sources(citation, bibliography, corpus, *, choices=None):
    """Resolve each citation of a grouped marker; return located ids and the markers left unresolved."""
    located, pending = set(), []
    indices = citation_indices(citation)
    pieces = [f"[{index}]" for index in sorted(indices, key=int)] if len(indices) > 1 else split_citation(citation)
    for piece in pieces:
        ids = resolve(piece, bibliography, corpus, choices=choices)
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


def nearby_citation(text, first, last):
    """Find the citation that closes the sentence or paragraph containing text[first:last]."""
    def markers(window, offset):
        found = []
        for marker in citation_markers(window):
            position = window.find(marker)
            if position >= 0:
                found.append((offset + position, marker))
        return sorted(found)
    paragraph_end = text.find("\n\n", last)
    paragraph_end = len(text) if paragraph_end < 0 else paragraph_end
    after = markers(text[last:min(paragraph_end, last + 400)], last)
    if after:
        return after[0][1]
    paragraph_start = max(text.rfind("\n\n", 0, first), first - 250, 0)
    before = markers(text[paragraph_start:first], paragraph_start)
    return before[-1][1] if before else ""


def resolve(citation, bibliography, corpus, *, choices=None):
    if choices:
        selected = choices.get(citation_key(citation))
        if selected and any(item["id"] == selected for item in corpus):
            return [selected]
    found = set()
    citation = secondary(citation)
    numbered = bool(citation_indices(citation))
    citation_names = names_in(YEAR.sub("", citation))
    entries = references(citation, bibliography)
    if not entries and not numbered and YEAR.search(citation):
        entries = [citation]
    for entry in entries:
        doi = DOI.search(entry)
        candidates = corpus
        if doi:
            query = doi[0].casefold().rstrip(".,;)")
            exact = {item["id"] for item in corpus if (item["metadata"].get("doi") or "").casefold() == query}
            if exact:
                found.update(exact)
                continue
            candidates = [item for item in corpus if not item["metadata"].get("doi")]
        normalized_entry = normalized_words(entry)
        titled = set()
        for item in candidates:
            title = normalized_words(item["metadata"].get("title") or "")
            if len(title) >= 12 and title in normalized_entry:
                titled.add(item["id"])
        if titled:
            found.update(titled)
            continue
        years = {year[:4] for year in YEAR.findall(entry)}
        entry_tokens = names_in(entry)
        for item in candidates:
            meta = item["metadata"]
            author = names_in(meta.get("authors") or "")
            same_year = str(meta.get("year")) in years
            if same_year and author & entry_tokens and (numbered or author & citation_names):
                found.add(item["id"])
    return sorted(found)


def citation_preview(parts, bibliography, corpus, *, choices=None):
    """Check locally recognizable citation markers before invoking the language model."""
    markers = {}
    truncated = False
    for part in parts:
        if part["review"]:
            continue
        text = part["text"]
        citations = [marker for item in citation_markers(text)
                     for marker in ([f"[{index}]" for index in sorted(citation_indices(item), key=int)] or [item])]
        for citation in citations:
            key = citation_key(citation)
            if key not in markers:
                if len(markers) >= 200:
                    truncated = True
                    continue
                markers[key] = {"citation": citation, "pages": set()}
            markers[key]["pages"].add(part["page"])

    counts = {"located": 0, "missing": 0, "ambiguous": 0}
    pending = []
    for item in markers.values():
        matches = resolve(item["citation"], bibliography, corpus, choices=choices)
        state = "located" if len(matches) == 1 else "missing" if not matches else "ambiguous"
        counts[state] += 1
        if state != "located" and len(pending) < 20:
            options = [{"id": row["id"], "name": row["metadata"].get("title") or row.get("name") or row["id"]}
                       for row in corpus if row["id"] in matches]
            pending.append({**item, "pages": sorted(item["pages"])[:10], "status": state, "candidates": options})
    return {"counts": counts, "pending": pending, "truncated": truncated,
            "bibliography": bibliography_check(markers.values(), bibliography) if not truncated else None}


def bibliography_check(markers, bibliography):
    numbered = list(NUMBERED.finditer(bibliography))
    if numbered:
        entries = [(match[1] or match[2], bibliography[match.end():numbered[i + 1].start() if i + 1 < len(numbered) else len(bibliography)].strip())
                   for i, match in enumerate(numbered)]
    else:
        entries = [(None, line.strip()) for line in bibliography.splitlines() if YEAR.search(line) or DOI.search(line)]
    matched = set()
    missing, mismatches = [], []
    for item in markers:
        citation = item["citation"]
        refs = references(citation, bibliography)
        indexes = citation_indices(citation)
        doi = DOI.search(citation)
        found = {reference.strip() for reference in refs}
        links = [i for i, (number, entry) in enumerate(entries) if number in indexes or entry in found
                 or (doi and doi[0].casefold().rstrip(".,;)") in entry.casefold())]
        if links:
            matched.update(links)
            continue
        missing.append({"citation": citation, "pages": sorted(item["pages"])[:10]})
        proposed = suggest_marker(citation, entries)
        if proposed:
            mismatches.append({"citation": citation, **proposed})
    unused = [entry for i, (_, entry) in enumerate(entries) if i not in matched and entry]
    dois = [item[0].rstrip(".,;)") for item in DOI.finditer(bibliography)]
    return {"entries": len(entries), "missing": missing[:30], "missing_count": len(missing),
            "unused": unused[:30], "unused_count": len(unused), "mismatches": mismatches[:30],
            "dois": list(dict.fromkeys(dois))[:30]}


def suggest_marker(citation, entries):
    cited_year = YEAR.search(citation)
    if not cited_year:
        return None
    cited_author = author_words(secondary(citation).split(cited_year[0], 1)[0]).split()
    if not cited_author:
        return None
    proposals = []
    for _, entry in entries:
        year = YEAR.search(entry)
        surname = re.match(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*", entry)
        if not year or not surname:
            continue
        word = author_words(surname[0])
        if word == cited_author[0] and year[0] != cited_year[0]:
            proposals.append({"reason": "ano divergente", "suggestion": f"{surname[0]}, {year[0]}"})
        elif year[0] == cited_year[0] and 0.83 <= SequenceMatcher(None, word, cited_author[0]).ratio() < 1:
            proposals.append({"reason": "possível grafia divergente", "suggestion": f"{surname[0]}, {year[0]}"})
    unique = {(item["reason"], item["suggestion"]) for item in proposals}
    return proposals[0] if len(unique) == 1 else None


def grounded_citation(quote, proposed):
    span = quote_span(quote, proposed)
    if span:
        citation = quote[slice(*span)]
        if DOI.fullmatch(citation.strip("()")) or citation_indices(citation) or NARRATIVE_CITATION.fullmatch(citation):
            return citation
        if all(AUTHOR_YEAR.fullmatch(secondary(item)) for item in citation.strip("()").split(";")):
            return citation
    markers = citation_markers(quote)
    return next(iter(markers)) if len(markers) == 1 else ""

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


def group_entries(inner):
    """Split a parenthetical on ";" keeping ABNT author lists such as "SILVA; COSTA, 2020" together."""
    entries, names = [], []
    for piece in (item.strip(" .,") for item in inner.split(";")):
        if not piece:
            continue
        if YEAR.search(piece):
            entries.append("; ".join([*names, piece]))
            names = []
        else:
            names.append(piece)
    return entries + names


def author_year(entry):
    return bool(AUTHOR_YEAR.fullmatch(secondary(entry).replace(";", ",")))


def citation_key(citation):
    doi = DOI.search(citation)
    if doi:
        return doi[0].casefold().rstrip(".,;)")
    return author_words(secondary(citation))


INTRODUCERS = {"segundo", "conforme", "para", "como", "em", "no", "na", "nos", "nas", "ver", "veja", "apud", "por",
               "texto", "according", "as", "in", "see", "following", "de", "acordo", "com", "e", "o", "a", "os", "as"}


def trim_narrative(marker):
    """Drop the words that introduce a narrative citation, as in "Segundo Souza (2017)"."""
    words = marker.split(" ")
    while len(words) > 1 and normalize(words[0]) in INTRODUCERS:
        words.pop(0)
    return " ".join(words)


def citation_markers(text):
    found = [item[0].rstrip(".,;)") for item in DOI.finditer(text)]
    found.extend(item[0] for item in NUMBERED_MARKER.finditer(text) if citation_indices(item[0]))
    found.extend(trim_narrative(item[0]) for item in NARRATIVE_MARKER.finditer(text))
    for item in PARENTHESIS.finditer(text):
        entries = group_entries(item[1])
        if entries and all(author_year(entry) for entry in entries):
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
    for piece in group_entries(inner):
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
            and (names[0] in author_words(item["metadata"].get("authors") or "").split()
                 or names[0] in normalized_words(item["metadata"].get("authors") or "").split())]


def narrow(citation, ids, corpus):
    """Choose among same-surname, same-year candidates using co-authors and the cited initial."""
    raw = YEAR.sub("", secondary(citation))
    initials = [letter.casefold() for letter in re.findall(r"(?<![^\W\d_])([A-ZÀ-Ý])\.", raw)]
    names = [word for word in author_words(raw).split() if len(word) >= 3 and word not in LINKING_NAMES]
    if not names:
        return ids
    scores = {}
    for item in corpus:
        if item["id"] not in ids:
            continue
        authors = item["metadata"].get("authors") or ""
        tokens = author_words(authors).split()
        score = sum(name in tokens for name in names)
        if initials:
            for person in re.split(r";|\band\b|&|\be\b", authors):
                words = author_words(person).split()
                if names[0] in words and any(word[0] == initials[0] for word in words if word != names[0]):
                    score += 1
                    break
        scores[item["id"]] = score
    best = max(scores.values(), default=0)
    chosen = [key for key, value in scores.items() if value == best]
    return chosen if best and len(chosen) == 1 else ids


def resolve_sources(citation, bibliography, corpus, *, choices=None):
    """Resolve each citation of a grouped marker.

    Returns the located ids and, for each marker left unresolved, (marker, state, candidate ids)."""
    located, pending = set(), []
    for piece in split_citation(citation):
        ids = resolve(piece, bibliography, corpus, choices=choices)
        if len(ids) > 1:
            narrowed = set(ids) & set(metadata_match(piece, corpus))
            ids = sorted(narrowed) if len(narrowed) == 1 else ids
        if not ids:
            ids = metadata_match(piece, corpus)
        if len(ids) > 1:
            ids = narrow(piece, ids, corpus)
        if len(ids) == 1:
            located.update(ids)
        else:
            pending.append((piece, "ambígua" if ids else "não localizada", sorted(ids)))
    return sorted(located), pending


def marker_positions(text, first, last):
    window = text[first:last]
    found = set()
    for marker in citation_markers(window):
        for match in re.finditer(re.escape(marker), window):
            found.add((first + match.start(), first + match.end(), marker))
    return sorted(found)


def link_citation(text, first, last):
    """Attach the citation of the sentence, or the one closing the paragraph, to the claim text[first:last].

    Returns (citation, link): link is "mesma frase" or "fim do parágrafo", or empty when nothing applies."""
    from .segmentation import sentence_ends

    paragraph_start = text.rfind("\n\n", 0, first)
    paragraph_start = 0 if paragraph_start < 0 else paragraph_start
    paragraph_end = text.find("\n\n", last)
    paragraph_end = len(text) if paragraph_end < 0 else paragraph_end
    ends = sentence_ends(text)
    closed = text[:last].rstrip()[-1:] in ".!?"
    sentence_end = last if closed else min([end for end in ends if end >= last] + [paragraph_end])
    sentence_start = max([end for end in ends if end <= first] + [paragraph_start])
    inside = marker_positions(text, first, last)
    if inside:
        return inside[0][2], "mesma frase"
    after = marker_positions(text, last, paragraph_end)
    same = [item for item in after if item[0] < sentence_end + 2]
    if same:
        return same[0][2], "mesma frase"
    before = marker_positions(text, sentence_start, first)
    if before:
        return before[-1][2], "mesma frase"
    if after:
        start, end, marker = after[-1]
        # Only a citation that closes the paragraph, with no other citation in between, covers earlier sentences.
        if len(after) == 1 and not text[end:paragraph_end].strip(" .;:)]\n\t"):
            return marker, "fim do parágrafo"
    return "", ""


def nearby_citation(text, first, last):
    return link_citation(text, first, last)[0]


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
        entries = group_entries(citation.strip("()"))
        if entries and all(author_year(item) for item in entries):
            return citation
    markers = citation_markers(quote)
    return next(iter(markers)) if len(markers) == 1 else ""

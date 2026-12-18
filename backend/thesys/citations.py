import os
import re
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from difflib import SequenceMatcher

from .telemetry import timed
from .evidence import normalize, quote_span

DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b", re.I)
NUMBERED = re.compile(r"(?m)^[ \t]*(?:\[(\d+)\]|((?!(?:19|20)\d{2}[.)])\d+)[.)])[ \t]+")
NUMBERED_MARKER = re.compile(r"\[[\d,;\s\-–]{1,60}\]")
PARENTHESIS = re.compile(r"\(([^()\n]{2,160})\)")
AUTHOR_YEAR = re.compile(r"[^\W\d_][\w .,'’&–-]{1,100},\s*(?:19|20)\d{2}[a-z]?(?:,\s*pp?\.\s*\d+(?:[-–]\d+)?)?", re.I)
NARRATIVE_CITATION = re.compile(r"[^\W\d_][\w .,'’&–-]{1,100}\s+\((?:19|20)\d{2}[a-z]?\)", re.I)
NARRATIVE_MARKER = re.compile(
    r"\b(?:[A-ZÀ-Ý]\.\s*)*(?:(?:da|de|van|von|der)\s+)*[A-ZÀ-Ý][^\W\d_]+(?:[-'’][^\W\d_]+)*(?:\s+(?:(?:da|das|de|do|dos|van|von|der|e|and|&|apud)\s+)*"
    r"[A-ZÀ-Ý][^\W\d_]+){0,3}(?:\s+et\s+al\.?)?\s*\((?:19|20)\d{2}[a-z]?\)", re.UNICODE)
LINKING_NAMES = {"and", "apud", "al", "et", "junior", "neto", "filho"}
NAME_PARTICLES = {"da", "das", "de", "do", "dos", "van", "von", "der", "del", "du", "la", "le"}
SHORT_REFERENCE = re.compile(r"(?i)\b(?:ibid(?:em)?\.?|op\.\s*cit\.)")
SHORT_MARKER = re.compile(r"(?i)\((?:[^()\n]{1,60},\s*)?(?:ibid(?:em)?\.?|op\.\s*cit\.)(?:\s*,[^()\n]{1,30})?\)")
BARE_SHORT_MARKER = re.compile(r"\b(?:[Ii]bid(?:em)?\.|[A-ZÀ-Ý][^\W\d_]+,\s*op\.\s*cit\.)")
SUPERSCRIPT = re.compile(r"(?<=[^\W\d_])[⁰¹²³⁴⁵⁶⁷⁸⁹]+(?:[,–-][⁰¹²³⁴⁵⁶⁷⁸⁹]+)*")
SUPERSCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
INSTITUTIONS = {
    "opas": ("opas", "paho", "organização pan-americana da saúde", "organização pan-americana de saúde",
             "pan american health organization", "organización panamericana de la salud"),
    "oms": ("oms", "who", "organização mundial da saúde", "organização mundial de saúde",
            "world health organization", "organización mundial de la salud"),
    "ibge": ("ibge", "Instituto Brasileiro de Geografia e Estatística", "Brazilian Institute of Geography and Statistics"),
    "ipea": ("ipea", "Instituto de Pesquisa Econômica Aplicada", "Institute for Applied Economic Research"),
    "onu": ("onu", "un", "Organização das Nações Unidas", "United Nations", "Naciones Unidas"),
    "unicef": ("unicef", "Fundo das Nações Unidas para a Infância", "United Nations Children's Fund"),
    "cdc": ("cdc", "Centers for Disease Control and Prevention", "Centros de Controle e Prevenção de Doenças"),
    "nih": ("nih", "National Institutes of Health", "Institutos Nacionais de Saúde"),
    "anvisa": ("anvisa", "Agência Nacional de Vigilância Sanitária", "Brazilian Health Regulatory Agency"),
    "sus": ("sus", "Sistema Único de Saúde", "Unified Health System"),
    "datasus": ("datasus", "Departamento de Informática do SUS", "Departamento de Informática do Sistema Único de Saúde"),
    "ms": ("ms", "ministério da saúde", "brasil ministério da saúde", "ministry of health"),
}
INSTITUTION_OVERRIDES = ContextVar("institutions", default=())


@contextmanager
def institution_scope(aliases):
    token = INSTITUTION_OVERRIDES.set(tuple(sorted((key, tuple(values)) for key, values in (aliases or {}).items())))
    try:
        yield
    finally:
        INSTITUTION_OVERRIDES.reset(token)


@lru_cache(maxsize=128)
def institution_patterns(overrides):
    names = dict(INSTITUTIONS)
    for canonical, aliases in overrides:
        names[canonical] = (*names.get(canonical, ()), canonical, *aliases)
    entries = [(normalized_words(alias), canonical) for canonical, aliases in names.items() for alias in aliases]
    return [(canonical, re.compile(r"\b" + re.escape(alias) + r"\b"))
            for alias, canonical in sorted(set(entries), key=lambda item: (-len(item[0]), item)) if alias]


def institutions_in(text):
    words = author_words(text).split()
    return set(words) & (INSTITUTIONS.keys() | dict(INSTITUTION_OVERRIDES.get()).keys())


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
    rf"(?P<name>(?:(?:de|da|van|von|der)\s+)*{AUTHOR_NAME}(?:[ \t]+(?:(?:de|da|van|von|der)\s+)*{AUTHOR_NAME}){{0,2}})",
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
SENTENCE_END = re.compile(r"(?<!\bet al)(?<!\bp)(?<!\bpp)(?<!\bop)[.!?][”’\"')\]]*\s+|\n[^\S\n]*\n", re.I)


def marker_spans(text):
    """Find literal marker groups in document order, preserving their offsets."""
    markers = [(match.start(), match.end(), match[0]) for match in NARRATIVE_MARKER.finditer(text)]
    markers.extend((match.start(), match.end(), match[0])
                   for match in NUMBERED_MARKER.finditer(text) if citation_indices(match[0]))
    for match in PARENTHESIS.finditer(text):
        entries = group_entries(match[1])
        if entries and all(author_year(entry) for entry in entries):
            markers.append((match.start(), match.end(), match[0]))
    for match in DOI.finditer(text):
        if not any(first <= match.start() < last for first, last, _ in markers):
            marker = match[0].rstrip(".,;)")
            markers.append((match.start(), match.start() + len(marker), marker))
    return sorted(markers)


def paragraph_sources(text, offset, page):
    return [{"start": offset + first, "end": offset + last, "page": page, "marker": marker}
            for first, last, marker in marker_spans(text)]


def layout_markers(page, numbered):
    features = page.get("features", {})
    text = page["text"]
    notes = {str(note["number"]): note for note in features.get("footnotes", [])}
    candidates = {item["start"]: item for item in features.get("superscripts", [])}
    for match in SUPERSCRIPT.finditer(text):
        candidates.setdefault(match.start(), {"start": match.start(), "end": match.end(), "value": match[0]})
    markers = []
    for item in candidates.values():
        number = item["value"].translate(SUPERSCRIPT_DIGITS)
        note = notes.get(number)
        before = text[:item["start"]]
        if re.search(r"(?:\d|\b(?:m|mm|cm|km|mg|kg|s|CO))$", before):
            continue
        numeric = f"[{number}]"
        if note:
            matches = marker_spans(note["text"])
            year = YEAR.search(note["text"])
            author = re.match(r"[^\W\d_][\w'’ -]{1,70}(?=,)", note["text"])
            marker = matches[0][2] if len(matches) == 1 else (
                note["text"] if SHORT_REFERENCE.search(note["text"]) else
                f"{author[0]}, {year[0]}" if author and year else "")
            if marker:
                markers.append({**item, "marker": marker, "page": page["number"], "kind": "rodapé",
                                "target": {"page": page["number"], "start": note["start"], "end": note["end"]}})
        elif citation_indices(numeric) & numbered:
            markers.append({**item, "marker": numeric, "page": page["number"], "kind": "sobrescrito"})
    return markers


def contextual_markers(text, offset, page, markers, history):
    matches = list(SHORT_MARKER.finditer(text))
    matches.extend(match for match in BARE_SHORT_MARKER.finditer(text)
                   if not any(item.start() <= match.start() < item.end() for item in matches))
    shorthand = [{"start": offset + match.start(), "end": offset + match.end(), "page": page, "marker": match[0]}
                 for match in matches]
    found = []
    for item in sorted([*markers, *shorthand], key=lambda row: (row["start"], row["end"])):
        raw = item["marker"]
        short = SHORT_REFERENCE.search(raw)
        if short:
            if short[0].casefold().startswith("ibid"):
                candidates = {citation_key(history[-1]): history[-1]} if history else {}
            else:
                names = names_in(raw[:short.start()])
                candidates = {citation_key(marker): marker for marker in history
                              if names and names <= names_in(YEAR.sub("", marker))}
            if len(candidates) != 1:
                continue
            item = {**item, "marker": next(iter(candidates.values())), "shorthand": short[0]}
        elif len(split_citation(raw)) == 1 and len(citation_indices(raw)) <= 1:
            history.append(raw)
        else:
            history.append("")
        if item["marker"]:
            found.append(item)
    return found


MARKER_SEPARATOR = " · "


def joined_markers(markers):
    """Preserve each physical group, including numeric ranges, DOI and ABNT author lists."""
    return MARKER_SEPARATOR.join(dict.fromkeys(markers))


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
        marker = joined_markers(item["marker"] for item in local) if local else literal
        located = next((item for item in local if item["marker"] == marker or citation_key(item["marker"]) == citation_key(marker)), None)
        reason = "Marcador bibliográfico na mesma frase da afirmação."
        if located and located.get("kind") == "rodapé":
            reason = "A chamada no trecho aponta para uma referência no rodapé da página."
        elif located and located.get("kind") == "sobrescrito":
            reason = "Número sobrescrito no trecho ligado à bibliografia."
        if located and located.get("shorthand"):
            reason += f" A expressão {located['shorthand']} retoma uma referência anterior identificada no texto."
        if re.search(r"(?i)\bapud\b", marker):
            reason += " A passagem foi atribuída à fonte secundária indicada por apud."
        return {"citation": marker, "citation_origin": "explicita", "citation_reason": reason,
                **({"citation_location": located["target"]} if located and "target" in located else {})}
    excerpt = text[first:last]
    mention = author_mention(excerpt, corpus)
    span = quote_span(excerpt, proposed)
    if not mention and span and mentioned_sources(excerpt[slice(*span)], corpus):
        mention = excerpt[slice(*span)]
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
    match = re.search(rf"\b({AUTHOR_NAME}(?:\s+(?:(?:de|da|van|der|von)\s+)*{AUTHOR_NAME}){{0,2}})\s+et\s+al\.", text)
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


# Letters that Unicode does not decompose: "Baskıcı" is cited as "Baskici", and "Sørensen" as "Sorensen".
PLAIN_LETTERS = str.maketrans({"ı": "i", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "æ": "ae", "œ": "oe", "þ": "th"})


def normalized_words(text):
    return " ".join(re.findall(r"\w+", normalize(text).translate(PLAIN_LETTERS)))


def author_words(text):
    words = normalized_words(text)
    for canonical, pattern in institution_patterns(INSTITUTION_OVERRIDES.get()):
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
    citation = secondary(citation)
    doi = DOI.search(citation)
    if doi:
        return doi[0].casefold().rstrip(".,;)")
    return author_words(citation)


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
    if MARKER_SEPARATOR in citation:
        return list(dict.fromkeys(entry for group in citation.split(MARKER_SEPARATOR)
                                  for entry in references(group, bibliography)))
    doi = DOI.search(citation)
    if doi:
        return [doi[0]]
    entries = bibliography if isinstance(bibliography, list) else bibliography_catalog(bibliography)
    indices = citation_indices(citation)
    if indices:
        return [entry["text"] for entry in entries if entry["number"] in indices]
    citation = secondary(citation)
    years = set(YEAR.findall(citation))
    names = names_in(YEAR.sub("", citation))
    if not years or not names:
        return []
    return [entry["text"] for entry in entries if years.intersection(YEAR.findall(entry["text"]))
            and names.intersection(names_in(re.split(YEAR, entry["text"], maxsplit=1)[0]))]


ENTRY_START = re.compile(r"^(?:\[\d+\]|\d+[.)]\s|[A-ZÀ-Ý][A-ZÀ-Ý'’\- ]{1,40},|[A-ZÀ-Ý][\w'’\-]+,\s*[A-ZÀ-Ý]\.|_{3,})")


def bibliography_entries(bibliography):
    """Join reference entries that the PDF extraction broke into several lines."""
    entries = []
    for line in bibliography.splitlines():
        stripped = line.strip()
        if not stripped:
            if entries and entries[-1] and YEAR.search(entries[-1]):
                entries.append("")
            continue
        previous = entries[-1] if entries else ""
        complete = bool(YEAR.search(previous)) and previous.endswith((".", ".]"))
        if not previous or ENTRY_START.match(stripped) or complete or len(previous) > 600:
            entries.append(stripped)
        else:
            entries[-1] = (previous[:-1] if previous.endswith("-") else previous + " ") + stripped
    return [entry for entry in entries if entry]


def numbered_entries(bibliography):
    """The numbers of a numbered reference list ("[1] ...", "2. ..."); none when the numbers found are stray page or
    article numbers rather than a list that starts near 1 and mostly increases."""
    matches = list(NUMBERED.finditer(bibliography))
    numbers = [int(match[1] or match[2]) for match in matches]
    if not numbers or min(numbers) > 3:
        return []
    if len(numbers) < 3 and len(bibliography_entries(bibliography)) > 3 * len(numbers) + 2:
        return []
    increasing = sum(later > earlier for earlier, later in zip(numbers, numbers[1:]))
    return matches if increasing >= 0.8 * (len(numbers) - 1) else []


def bibliography_catalog(bibliography, corpus=None):
    numbered = numbered_entries(bibliography)
    if numbered:
        entries = [{"number": match[1] or match[2],
                    "text": bibliography[match.end():numbered[index + 1].start() if index + 1 < len(numbered)
                                         else len(bibliography)].strip()} for index, match in enumerate(numbered)]
    else:
        entries = [{"number": None, "text": entry} for entry in bibliography_entries(bibliography)
                   if YEAR.search(entry) or DOI.search(entry)]
    if corpus is not None:
        for entry in entries:
            entry["author"] = bibliography_author(entry["text"])
            entry["documents"] = entry_documents(entry["text"], corpus)
    return entries


def bibliography_author(text):
    author = re.match(r"(?:[A-ZÀ-Ý]\.\s*)*[^\W\d_][\w'’ -]{1,70}(?:,\s*(?:[A-ZÀ-Ý]\.\s*)+)?", text)
    return author[0].strip() if author else ""


def entry_documents(text, corpus):
    doi = DOI.search(text)
    tokenized = f" {normalized_words(text)} "
    years = {year[:4] for year in YEAR.findall(text)}
    first = bibliography_author(text)
    exact, titled, by_author = [], [], []
    for article in corpus:
        meta = article["metadata"]
        registered = (meta.get("doi") or "").casefold().rstrip(".,;)")
        if doi and registered:
            if registered == doi[0].casefold().rstrip(".,;)"):
                exact.append(article["id"])
            continue
        title = normalized_words(meta.get("title") or "")
        if len(title) >= 12 and f" {title} " in tokenized:
            titled.append(article["id"])
        elif first and article_years(meta) & years and matches_author(first, meta.get("authors") or ""):
            by_author.append(article["id"])
    def consistent(ids):
        # A reference naming another first author shares a DOI or title only when entries were merged or broken.
        surnames = {word for word in author_tokens(first) if len(word) > 2}
        if not surnames:
            return ids
        authors = {article["id"]: article["metadata"].get("authors") for article in corpus if article["id"] in ids}
        return [key for key in ids if not authors.get(key) or surnames & set(author_tokens(authors[key]))]
    return sorted(consistent(exact) or consistent(titled) or by_author)


FILE_LABEL = re.compile(r"\(([A-ZÀ-Ý][^()]{0,80}?),?\s*((?:19|20)\d\d)[a-z]?\)")


def file_label(name):
    """The researcher's own author-date label in the file name, as in "(Silva et al., 2018) Calf circumference.pdf".

    Returns {"authors", "year"} or None. 170 of the 188 articles of the Tese library are named this way, and in 62 of
    them the PDF metadata has no authors or other ones (docs/analise-arquitetura-nota-10.md, 4.2.2)."""
    match = FILE_LABEL.search(name or "")
    if not match:
        return None
    names = re.split(r"\s*(?:,|;|&|\be\b|\band\b)\s*", re.sub(r"(?i)\bet\s*al\b\.?", "", match.group(1)))
    authors = "; ".join(part.strip(" .") for part in names if len(part.strip(" .")) > 1)
    return {"authors": authors, "year": match.group(2)} if authors else None


def labeled(corpus):
    """The corpus with each file-name label in its metadata, where article_years and author_lists read it."""
    items = []
    for item in corpus:
        label = file_label(item.get("name"))
        meta = item.get("metadata") or {}
        items.append({**item, "metadata": {**meta, "file_label": label}} if label and "file_label" not in meta else item)
    return items


def article_years(meta):
    """Every year an article can be cited by: the issue year, the online year, the open registry's year and the
    year in the file name."""
    registry, label = meta.get("registry") or {}, meta.get("file_label") or {}
    return {str(year) for year in [meta.get("year"), *(meta.get("years") or ()), registry.get("year"), label.get("year")]
            if year}


def author_lists(meta):
    """The extracted author list and, when known, the open registry's (open_metadata) and the file name's."""
    lists = [meta.get("authors") or "", (meta.get("registry") or {}).get("authors") or "",
             (meta.get("file_label") or {}).get("authors") or "", meta.get("printed_byline") or ""]
    return [item for index, item in enumerate(lists) if item and item not in lists[:index]]


def cites_author(citation, meta):
    """An author-date citation names the work's first author: the cited name must lead one of the author lists.

    With the open registry's complete bylines, a co-author match tied citations of works absent from the library to
    another article of the same year (8 of 44 in the Tese set, docs 4.2.3). CITATION_COAUTHORS=1 restores it."""
    coauthors = os.environ.get("CITATION_COAUTHORS") == "1"
    return any(matches_author(citation, authors) and (coauthors or leads(citation, authors))
               for authors in author_lists(meta))


def printed_byline(text):
    """A wrapped semicolon-delimited byline directly under the title, before affiliations."""
    blocks = re.split(r"\n[ \t]*\n", text[:2200].strip(), maxsplit=2)
    if len(blocks) < 2 or len(blocks[0]) < 12:
        return ""
    names = [" ".join(person.split()) for person in blocks[1].split(";")]
    if len(names) < 3:
        return ""
    person = r"[A-ZÀ-Ý][\w.'’\-]+(?:\s+(?:(?:da|de|do|das|dos|van|von)\s+)*[A-ZÀ-Ý][\w.'’\-]+){1,5}"
    if not all(re.fullmatch(person, name) for name in names[:2]):
        return ""
    return "; ".join(dict.fromkeys(name for name in names if re.fullmatch(person, name)))


def leads(citation, authors):
    """The first name of the citation is the first author of the list."""
    author = (YEAR.split(secondary(citation), maxsplit=1)[0]).strip(" ,(")
    cited = re.split(r"(?i)\s*(?:&|\band\b|\be\b|;|\bet al\b)\s*", author)[0]
    first = re.split(r";|\band\b|&", authors)[0]
    for aliases in (True, False):  # "MINISTÉRIO DA SAÚDE" and "Brasil. Ministério da Saúde" in the same form
        names = [word for word in author_tokens(cited, institutional_aliases=aliases) if len(word) > 1]
        if names and set(names) <= set(author_tokens(first, institutional_aliases=aliases)):
            return True
    return False


def first_author_of(citation, meta):
    """The cited surname is the work's first author in some author list."""
    author = (YEAR.split(secondary(citation), maxsplit=1)[0]).strip(" ,(")
    names = [word for word in author_tokens(re.split(r"(?i)\s*(?:&|\band\b|\be\b|;)\s*", author)[0]) if len(word) > 1]
    for authors in author_lists(meta):
        first = re.split(r";|\band\b|&", authors)[0]
        tokens = set(author_tokens(first, institutional_aliases=False))
        if names and set(names) <= tokens:
            return True
    return False


def prefer_first_author(citation, ids, corpus):
    """Among candidates, keep those where the cited name is the first author, when there are any."""
    by_id = {item["id"]: item for item in corpus}
    first = [item for item in ids if first_author_of(citation, by_id[item]["metadata"])]
    return first or ids


def split_citation(citation):
    """Split grouped citations such as "(Silva, 2020; Souza et al., 2019)" into individual markers."""
    text = citation.strip()
    if MARKER_SEPARATOR in text:
        return [piece for group in text.split(MARKER_SEPARATOR) for piece in split_citation(group)]
    if DOI.search(text) or citation_indices(text):
        return [text]
    inner = text[1:-1] if text.startswith("(") and text.endswith(")") else text
    expanded = []
    for piece in group_entries(inner):
        piece = re.sub(r"\s*\((\s*(?:19|20)\d{2}[a-z]?[^()]*)\)", r", \1", piece)
        years = YEAR.findall(piece)
        names = YEAR.sub("", piece).strip(" ,.")
        expanded.extend([f"{names}, {year}" for year in years]
                        if len(years) > 1 and names and secondary(piece) == piece else [piece])
    return expanded or [text]


def author_tokens(text, *, institutional_aliases=True):
    words = author_words(text) if institutional_aliases else normalized_words(text)
    words = [word for word in words.split() if not word.isdecimal() and word not in LINKING_NAMES | {"e"}]
    tokens = [word for word in words if word not in NAME_PARTICLES]
    # "Das" is also a surname: at the end of the name, or before initials alone, it is not a particle.
    if words and words[-1] in NAME_PARTICLES:
        tokens.append(words[-1])
    elif words and words[0] in NAME_PARTICLES and all(len(word) == 1 for word in words[1:]):
        tokens.append(words[0])
    return tokens


def matches_author(citation, authors):
    author = (YEAR.split(secondary(citation), maxsplit=1)[0]).strip(" ,(")
    # ABNT lists the authors with ";" ("SILVA; COSTA, 2020"): each one is a person, as in strictly_cites.
    groups = [author_tokens(group) for group in re.split(r"(?i)\s*(?:&|;|\band\b|\be\b)\s*", author)]
    metadata = [author_tokens(group, institutional_aliases=aliases)
                for group in re.split(r";|\band\b|&", authors) for aliases in (True, False)]
    for group in groups:
        names = [word for word in group if len(word) > 1]
        initials = [word for word in group if len(word) == 1]
        if not names or not any(set(names) <= set(tokens) and
                                all(any(token.startswith(initial) for token in tokens if token not in names)
                                    for initial in initials) for tokens in metadata):
            return False
    return bool(groups)


PARTICLES = {"et", "al", "de", "da", "do", "dos", "das", "e", "and", "van", "von", "der", "den", "la", "le", "di", "del"}


def strict_words(text):
    """Whole name words with hyphenated compounds kept intact ("pu-lin", "perez-belmonte")."""
    plain = unicodedata.normalize("NFKD", (text or "").casefold().translate(PLAIN_LETTERS)).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z]+(?:-[a-z]+)*", plain)


def strictly_cites(citation, meta):
    """The cited surnames appear as whole words of one person: "Lin" does not match "Pu-lin Yu" and "Perez" does
    not match "Pérez-Belmonte" (a compound surname is cited in full)."""
    author = (YEAR.split(secondary(citation), maxsplit=1)[0]).strip(" ,(")
    groups = [[word for word in strict_words(group) if len(word) > 1 and word not in PARTICLES]
              for group in re.split(r"(?i)\s*(?:&|\band\b|\be\b|;)\s*", author)]
    groups = [group for group in groups if group]
    if not groups:
        return False
    people = [set(strict_words(person)) for authors in author_lists(meta)
              for person in re.split(r";|\band\b|&", authors)]
    return all(any(set(group) <= person for person in people) for group in groups)


def metadata_match(citation, corpus):
    years = {year[:4] for year in YEAR.findall(secondary(citation))}
    exact = [item["id"] for item in corpus if article_years(item["metadata"]) & years
             and cites_author(citation, item["metadata"])]
    by_id = {item["id"]: item for item in corpus}
    strict = [item for item in exact if strictly_cites(citation, by_id[item]["metadata"])]
    if strict or not years:
        return prefer_first_author(citation, strict, corpus) if strict else exact
    # R-20: online-first and print years often differ by one. Accept a year one off only when a single work by
    # these authors fits, so the tolerance cannot pick between two candidates.
    near = {str(int(year) + delta) for year in years for delta in (-1, 1)}
    close = prefer_first_author(citation, [item["id"] for item in corpus if article_years(item["metadata"]) & near
                                           and cites_author(citation, item["metadata"])], corpus)
    # A same-year work that only shares a fragment of a name ("Pu-lin" for "Lin") loses to the single work one
    # year off that cites the name in full.
    if exact and len(close) == 1 and strictly_cites(citation, by_id[close[0]]["metadata"]):
        return close
    if exact:
        return prefer_first_author(citation, exact, corpus)
    if len(close) == 1:
        return close
    # R-20: a work whose year the extractor could not read is matched by its authors alone, again only when it is
    # the single candidate (a dated work by the same authors always wins).
    undated = prefer_first_author(citation, [item["id"] for item in corpus if not article_years(item["metadata"])
                                             and cites_author(citation, item["metadata"])], corpus)
    return undated if len(undated) == 1 and not close else []


def near_works(citation, corpus):
    """Works the citation may mean although its name or year differs a little: the first author shares the surname, or
    part of a compound one, and the year is at most two away. Only the content can tell whether one of them is cited."""
    years = [int(year[:4]) for year in YEAR.findall(secondary(citation))]
    first = re.split(r"(?i)\s*(?:;|&|\band\b|\be\b|\bet al\b)\s*",
                     YEAR.split(secondary(citation), maxsplit=1)[0].strip(" ,("))[0]
    words = [word for word in strict_words(first) if len(word) > 2 and word not in PARTICLES]
    if not years or not words:
        return []
    # The registry may keep one half of a compound surname: "Prabu Kumar" is there as "Archana Kumar".
    cited = {part for word in words for part in (word, *word.split("-")) if len(part) > 2}
    found = []
    for item in corpus:
        known = [int(year) for year in article_years(item["metadata"])]
        if known and min(abs(year - other) for year in known for other in years) > 2:
            continue
        for authors in author_lists(item["metadata"]):
            lead = strict_words(re.split(r";|\band\b|&", authors)[0])
            if cited & {part for word in lead for part in (word, *word.split("-"))}:
                found.append(item["id"])
                break
    return found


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


def first_author(citation, ids, corpus):
    """An author-date citation names the first author: prefer the one candidate whose byline starts with that name."""
    author = YEAR.split(secondary(citation), maxsplit=1)[0]
    first = re.split(r"(?i)\s*(?:;|&|\band\b|\be\b|\bet al\b)\s*", author.strip(" ,("))[0]
    names = [word for word in author_tokens(first) if len(word) > 1]
    if not names:
        return ids
    chosen = [item["id"] for item in corpus if item["id"] in ids and set(names) <= set(
        author_tokens(re.split(r";|\band\b|&", item["metadata"].get("authors") or "")[0]))]
    return chosen if len(chosen) == 1 else ids


def same_work(ids, corpus):
    """Copies of one article (the same DOI, or the same title and year) are one source: keep either."""
    dois = {((item["metadata"].get("doi") or "").strip().casefold()) for item in corpus if item["id"] in ids}
    if len(dois) == 1 and next(iter(dois)):
        # The same work in two files, as a translation next to the original.
        return [min(ids)]
    keys = {(normalized_words(item["metadata"].get("title") or "")[:120], str(item["metadata"].get("year")))
            for item in corpus if item["id"] in ids}
    title = next(iter(keys))[0] if len(keys) == 1 else ""
    return [min(ids)] if len(title) >= 12 else ids


@timed("resolucao_citacao")
def resolve_sources(citation, bibliography, corpus, *, choices=None):
    """Resolve each citation of a grouped marker.

    Returns the located ids and, for each marker left unresolved, (marker, state, candidate ids)."""
    located, pending = set(), []
    corpus = labeled(corpus)
    if isinstance(bibliography, str):
        bibliography = bibliography_catalog(bibliography, corpus)
    pieces = []
    for group in citation.split(MARKER_SEPARATOR):
        indices = citation_indices(group)
        if len(indices) > 1:
            pieces.extend(f"[{index}]" for index in sorted(indices, key=int))
        else:
            pieces.extend(split_citation(group))
    for piece in pieces:
        ids = resolve(piece, bibliography, corpus, choices=choices)
        if len(ids) > 1:
            narrowed = set(ids) & set(metadata_match(piece, corpus))
            ids = sorted(narrowed) if len(narrowed) == 1 else ids
        if not ids:
            ids = metadata_match(piece, corpus)
        if len(ids) > 1:
            ids = narrow(piece, ids, corpus)
        if len(ids) > 1:
            ids = first_author(piece, ids, corpus)
        if len(ids) > 1:
            ids = same_work(ids, corpus)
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
    groups = [marker for _, _, marker in marker_spans(text[sentence_start:sentence_end])]
    if len(groups) > 1:
        return joined_markers(groups), "mesma frase"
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
    citation = secondary(citation)
    if DOI.search(citation):
        return entry_documents(citation, corpus)
    catalog = bibliography if isinstance(bibliography, list) else bibliography_catalog(bibliography, corpus)
    matched = set(references(citation, catalog))
    found = {document for entry in catalog if entry["text"] in matched for document in entry.get("documents", [])}
    initials = any(len(word) == 1 for word in author_tokens(YEAR.split(citation, maxsplit=1)[0]))
    if initials and not citation_indices(citation):
        known_incompatible = {article["id"] for article in corpus
                              if (authors := article["metadata"].get("authors")) and not matches_author(citation, authors)}
        found.difference_update(known_incompatible)
    precise = metadata_match(citation, corpus)
    if precise:
        narrowed = found.intersection(precise)
        return sorted(narrowed or found or precise)
    return sorted(found)


def citation_diagnostic(citation, catalog, corpus, matches=()):
    if matches:
        return "referencia_ambigua", list(matches)
    entries = references(citation, catalog)
    proposals = {}
    cited_year = YEAR.search(citation)
    quoted_doi = DOI.search(citation)
    for doc in corpus:
        data = doc["metadata"]
        title = normalized_words(data.get("title") or "")
        doi = (data.get("doi") or "").casefold()
        same_reference = any((doi and doi in entry.casefold()) or
                             (len(title.split()) >= 3 and title in normalized_words(entry))
                             for entry in entries)
        author = data.get("authors") or ""
        if same_reference and (not author or not data.get("year")):
            proposals.setdefault("metadados_incompletos", []).append(doc["id"])
        elif cited_year and matches_author(citation, author) and cited_year[0][:4] not in article_years(data):
            code = "ano_divergente" if data.get("year") else "metadados_incompletos"
            proposals.setdefault(code, []).append(doc["id"])
        elif cited_year and cited_year[0][:4] in article_years(data) and author:
            start = author_words(citation[:cited_year.start()]).split()
            surname = author_words(re.split(r"[,;]", author)[0]).split()
            if start and surname and any(0.83 <= SequenceMatcher(None, start[0], word).ratio() < 1 for word in surname):
                proposals.setdefault("grafia_divergente", []).append(doc["id"])
    if proposals:
        code = next(iter(proposals))
        return code, list(dict.fromkeys(key for ids in proposals.values() for key in ids))
    if institutions_in(citation):
        return "autor_institucional", []
    if not catalog and not quoted_doi:
        return "sem_bibliografia", []
    return "ausente", []


def citation_preview(parts, bibliography, corpus, *, choices=None):
    """Check locally recognizable citation markers before invoking the language model."""
    markers = {}
    for part in parts:
        if part["review"]:
            continue
        text = part["text"]
        physical = [item["marker"] for item in part.get("citation_context", {}).get("markers", [])
                    if item["start"] >= part.get("start", 0) and (item.get("kind") or item.get("shorthand"))]
        citations = [marker for item in [*citation_markers(text), *physical]
                     for marker in ([f"[{index}]" for index in sorted(citation_indices(item), key=int)] or [item])]
        for citation in citations:
            key = citation_key(citation)
            if key not in markers:
                markers[key] = {"citation": citation, "pages": set(), "occurrences": 0}
            markers[key]["occurrences"] += 1
            markers[key]["pages"].add(part["page"])

    counts = {"located": 0, "missing": 0, "ambiguous": 0}
    pending = []
    reasons = {}
    catalog = bibliography_catalog(bibliography, corpus)
    for item in markers.values():
        matches = resolve(item["citation"], catalog, corpus, choices=choices)
        state = "located" if len(matches) == 1 else "missing" if not matches else "ambiguous"
        counts[state] += 1
        if state != "located":
            reason, candidates = citation_diagnostic(item["citation"], catalog, corpus, matches)
            reasons[reason] = reasons.get(reason, 0) + 1
            options = [{"id": row["id"], "name": row["metadata"].get("title") or row.get("name") or row["id"]}
                       for row in corpus if row["id"] in candidates][:10]
            pending.append({**item, "pages": sorted(item["pages"])[:10], "status": state, "candidates": options, "reason": reason})
    return {"counts": counts, "pending": pending, "truncated": False, "reasons": reasons,
            "coverage_percent": round(100 * counts["located"] / len(markers), 1) if markers else None,
            "bibliography": bibliography_check(markers.values(), bibliography, catalog=catalog)}


def bibliography_check(markers, bibliography, *, catalog=None):
    catalog = bibliography_catalog(bibliography) if catalog is None else catalog
    entries = [(entry["number"], entry["text"]) for entry in catalog]
    matched = set()
    missing, mismatches = [], []
    for item in markers:
        citation = item["citation"]
        refs = references(citation, catalog)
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
            "dois": list(dict.fromkeys(dois))[:30], **bibliography_coverage(catalog)}


def bibliography_coverage(catalog):
    states = {"available": 0, "ambiguous": 0, "unavailable": 0}
    missing = []
    for entry in catalog:
        count = len(entry.get("documents", []))
        state = "available" if count == 1 else "ambiguous" if count else "unavailable"
        states[state] += 1
        if count != 1 and len(missing) < 30:
            missing.append({"entry": entry["text"], "status": state})
    return {"library_coverage": states, "library_pending": missing}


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

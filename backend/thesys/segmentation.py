from .telemetry import timed

import math
import re
from bisect import bisect_left

from .citations import (ANAPHORA, DEFAULT_INHERITANCE_PARAGRAPHS, NUMBERED, citation_indices, citation_key,
                        contextual_markers, layout_markers, paragraph_sources, split_citation)
from .evidence import normalize
from .retrieval import HEADINGS, bibliography_boundary

SENTENCE_BREAK = re.compile(r"(?<!\bet al\.)(?<!\bp\.)(?<!\bpp\.)(?<!\bop\.)(?<=[.!?])[”’\"')\]]*(?=\s)|\n[^\S\n]*\n", re.I)
SUBSECTION_TITLES = re.compile(
    r"referencial teorico|fundamentacao teorica|revisao da literatura|objetivos(?: (?:gerais|especificos))?|"
    r"theoretical framework|literature review|research objectives"
)
MAX_EXCERPT_SPANS = 32
# Periods that do not end a sentence: abbreviations, initials and reference markers.
ABBREVIATION = re.compile(
    r"(?:\b(?:et\s+al|al|fig|figs|tab|eq|cap|caps|p|pp|v|vol|n|no|nº|ed|eds|org|orgs|coord|cf|ex|e\.g|i\.e|vs|"
    r"aprox|ca|sr|sra|dr|dra|prof|profa|séc|sec|op|cit|ibid|id|apud|jan|fev|mar|abr|jun|jul|ago|set|out|nov|dez|"
    r"inc|ltda|co|cia|min|máx|max|seg|art|arts|inc)|\b[A-ZÀ-Ý])\.$", re.I)


ALWAYS_ABBREVIATED = {"al", "fig", "figs", "tab", "eq", "cap", "caps", "p", "pp", "vol", "nº", "eds", "orgs", "coord",
                      "cf", "g", "e", "i", "vs", "aprox", "sr", "sra", "dr", "dra", "prof", "profa", "sec", "op",
                      "cit", "ibid", "apud", "ltda", "cia", "arts"}


def sentence_ends(text):
    ends = []
    for match in SENTENCE_BREAK.finditer(text):
        if match[0].startswith("\n"):
            ends.append(match.end())
            continue
        before = text[max(0, match.start() - 12):match.start()]
        following = text[match.end():match.end() + 3].lstrip()
        # Keep "et al. (2020)", "Fig. 2" and "p. 34" with their sentence; a lowercase start also continues it.
        abbreviation = ABBREVIATION.search(before)
        if abbreviation and following[:1]:
            word = normalize(abbreviation[0][:-1]).split()[-1] if abbreviation[0][:-1].strip() else ""
            initial = len(abbreviation[0]) == 2 and abbreviation[0][0].isupper()
            # Unambiguous abbreviations never end a sentence; initials and words such as "mar" or "set" only
            # continue it before a number, a parenthesis, a lowercase word or, for an initial, a name.
            if word in ALWAYS_ABBREVIATED or (initial and following[:1].isupper()) or \
                    following[:1].isdigit() or following[:1] in "([" or following[:1].islower():
                continue
        if following[:1].islower():
            continue
        ends.append(match.end())
    return ends


@timed("segmentacao")
def split_thesis(pages, scope, *, legacy=False, size=2200):
    pages = list(pages)
    chapter = (scope.get("chapter") or "").strip()
    started = not chapter
    ended = False
    chapter_number = ()
    done = False
    bibliography = []
    parts = []
    selected_paragraphs = 0
    inheritance_limit = scope.get("citation_inheritance_paragraphs", DEFAULT_INHERITANCE_PARAGRAPHS)
    previous = subsection = None
    subsection_paragraph = 0
    in_subsection = bool(scope.get("section"))
    last_page = None
    section_path = []
    history = []
    previous_text = ""
    numbered = set(scope.get("bibliography_indices", ()))
    boundaries = [bibliography_boundary(page["text"]) for page in pages]
    bibliography_index = next((index for index, boundary in enumerate(boundaries) if boundary), None)
    if bibliography_index is not None:
        for index in range(bibliography_index, len(pages)):
            boundary = boundaries[index] if index == bibliography_index else None
            numbered.update(match[1] or match[2] for match in
                            NUMBERED.finditer(pages[index]["text"], boundary.end() if boundary else 0))
    for page, heading in zip(pages, boundaries):
        if (last_page is not None and page["number"] != last_page + 1) or page["review"]:
            previous = subsection = None
            in_subsection = False
            previous_text = ""
            history.clear()
        last_page = page["number"]
        text = page["text"]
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
        features = page.get("features", {})
        layout_heads = {item["start"]: item["title"] for item in features.get("headings", [])}
        physical = layout_markers(page, numbered) if not page["review"] else []
        notes = {note["start"] for note in features.get("footnotes", [])}
        for match in re.finditer(r"\S[^\n]*(?:\n(?![^\S\n]*\n)[^\n]+)*", text):
            if match.start() in notes:
                continue
            paragraph = match[0]
            first_line = paragraph.splitlines()[0].strip()
            is_heading = subsection_heading(first_line) or match.start() in layout_heads
            if chapter and (normalize(chapter) in normalize(first_line) if legacy
                            else chapter_matches(first_line, chapter)):
                started = True
                chapter_number = heading_number(first_line)
                is_heading = True
            elif chapter and started and (re.match(r"(?i)^\s*(?:capítulo\s+|chapter\s+|\d+\s+[A-Z])", first_line)
                                          if legacy else closes_chapter(first_line, chapter_number)):
                if not legacy:
                    ended = True
                    break
                started = False
            if not started:
                continue
            if is_heading:
                previous = subsection = None
                subsection_paragraph = 0
                in_subsection = not page["review"]
                number = heading_number(first_line)
                level = len(number) or max(1, len(first_line) - len(first_line.lstrip("#")))
                section_path = [*section_path[:level - 1], first_line.lstrip("# ").strip()]
                previous_text = ""
            paragraph_start = match.start()
            if is_heading:
                newline = paragraph.find("\n")
                paragraph_start = match.end() if newline < 0 else match.start() + newline + 1
            body = text[paragraph_start:match.end()]
            markers = [] if page["review"] else contextual_markers(
                body, paragraph_start, page["number"], [
                    *paragraph_sources(body, paragraph_start, page["number"]),
                    *(item for item in physical if paragraph_start <= item["start"] < match.end()),
                ], history)
            context = {}
            if not is_heading and previous and ANAPHORA.match(paragraph):
                context["previous"] = previous
            if in_subsection and paragraph_start < match.end():
                subsection_paragraph += 1
                keys = {citation_key(piece) for item in markers for piece in split_citation(item["marker"])}
                single = len(keys) == 1 and not any(len(citation_indices(item["marker"])) > 1 for item in markers)
                if subsection_paragraph == 1:
                    subsection = markers[0] if single else None
                elif subsection and markers and (not single or keys != {citation_key(subsection["marker"])}):
                    subsection = None
                if subsection and 1 < subsection_paragraph <= inheritance_limit + 1:
                    context["subsection"] = subsection
            previous = markers[-1] if markers else None
            prior_text = previous_text
            previous_text = body[-400:] if not page["review"] else ""
            if not in_range:
                continue
            selected_paragraphs += 1
            if not scope.get("paragraph_first", 1) <= selected_paragraphs <= scope.get("paragraph_last", 50000):
                continue
            marker_starts = [marker["start"] for marker in markers]
            features = page.get("features", {})
            excluded = [item for category in ("captions", "margins", "footnotes") for item in features.get(category, ())]
            paragraph_words = len(re.findall(r"[^\W_]+", body))
            start = match.start()
            while start < match.end():
                end = min(start + size, match.end())
                if end < match.end():
                    split_start = start + size - 600
                    separators = list(re.finditer(r"[.!?]\s+|\n", text[split_start:end]))
                    if separators:
                        end = split_start + separators[-1].end()
                    crossing = next((marker for marker in markers if marker["start"] < end < marker["end"]), None)
                    if crossing:
                        end = crossing["end"]
                first_marker = max(0, bisect_left(marker_starts, start) - 1)
                last_marker = bisect_left(marker_starts, end)
                parts.append({"page": page["number"], "start": start, "end": end,
                              "text": text[start:end], "review": page["review"],
                              "citation_context": {**context, "markers": markers[first_marker:last_marker]},
                              "overlap_paragraph_words": paragraph_words,
                              "overlap_excluded": [[max(0, item["start"] - start), min(end, item["end"]) - start]
                                                   for item in excluded if item["start"] < end and start < item["end"]],
                              "overlap_quotes": [[max(0, item["start"] - start), min(end, item["end"]) - start]
                                                 for item in features.get("quotes", ()) if item["start"] < end and start < item["end"]],
                              "section_path": section_path, "preceding_text": (text[paragraph_start:start] or prior_text)[-400:],
                              **({"content_start": min(end, paragraph_start) - start} if start < paragraph_start else {})})
                start = end
    return parts, "\n".join(bibliography)


def subsection_heading(line):
    if HEADINGS.fullmatch(line) or SUBSECTION_TITLES.fullmatch(normalize(line)) or re.match(r"^#{1,6}\s+\S", line):
        return True
    if len(line) > 120 or re.search(r"[.!?]$", line):
        return False
    number = heading_number(line)
    return bool((number and number[0] < 100) or re.match(r"^(?:capitulo|chapter)\s+\d+\b", normalize(line))
                or line.isupper() and len(line.split()) >= 2)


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


def excerpt_spans(text):
    ends = sentence_ends(text)
    # Keep the schema small even when OCR produces many very short lines.
    step = max(1, math.ceil((len(ends) + 1) / MAX_EXCERPT_SPANS))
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

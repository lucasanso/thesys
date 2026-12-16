import math
import re
from bisect import bisect_left

from .citations import ANAPHORA, DEFAULT_INHERITANCE_PARAGRAPHS, citation_indices, citation_key, paragraph_sources, split_citation
from .evidence import normalize
from .retrieval import HEADINGS, REFERENCES

SENTENCE_BREAK = re.compile(r"(?<!\bet al\.)(?<!\bp\.)(?<!\bpp\.)(?<=[.!?])[”’\"')\]]*(?=\s)|\n[^\S\n]*\n", re.I)
SUBSECTION_TITLES = re.compile(
    r"referencial teorico|fundamentacao teorica|revisao da literatura|objetivos(?: (?:gerais|especificos))?|"
    r"theoretical framework|literature review|research objectives"
)
MAX_EXCERPT_SPANS = 32


def split_thesis(pages, scope, *, legacy=False, size=2200):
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
    for page in pages:
        if (last_page is not None and page["number"] != last_page + 1) or page["review"]:
            previous = subsection = None
            in_subsection = False
        last_page = page["number"]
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
            is_heading = subsection_heading(first_line)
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
            paragraph_start = match.start()
            if is_heading:
                newline = paragraph.find("\n")
                paragraph_start = match.end() if newline < 0 else match.start() + newline + 1
            markers = paragraph_sources(text[paragraph_start:match.end()], paragraph_start, page["number"]) if not page["review"] else []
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
            if not in_range:
                continue
            selected_paragraphs += 1
            if not scope.get("paragraph_first", 1) <= selected_paragraphs <= scope.get("paragraph_last", 50000):
                continue
            marker_starts = [marker["start"] for marker in markers]
            start = match.start()
            while start < match.end():
                end = min(start + size, match.end())
                if end < match.end():
                    split_start = start + size - 600
                    separators = list(re.finditer(r"[.!?]\s+|\n", text[split_start:end]))
                    if separators:
                        end = split_start + separators[-1].end()
                first_marker = max(0, bisect_left(marker_starts, start) - 1)
                last_marker = bisect_left(marker_starts, end)
                parts.append({"page": page["number"], "start": start, "end": end,
                              "text": text[start:end], "review": page["review"],
                              "citation_context": {**context, "markers": markers[first_marker:last_marker]},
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
    ends = [match.end() for match in SENTENCE_BREAK.finditer(text)]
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

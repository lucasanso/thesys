import math
import re

from .evidence import normalize
from .retrieval import REFERENCES

SENTENCE_BREAK = re.compile(r"(?<=[.!?])[”’\"')\]]*(?=\s)|\n[^\S\n]*\n")
MAX_EXCERPT_SPANS = 32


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

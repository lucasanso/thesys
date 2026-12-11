import math
import re

from .evidence import normalize
from .retrieval import REFERENCES

SENTENCE_BREAK = re.compile(r"(?<=[.!?])[”’\"')\]]*(?=\s)|\n[^\S\n]*\n")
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

import re
import unicodedata
from collections import deque
from difflib import SequenceMatcher

from pydantic import BaseModel

OUTSIDE_SCOPE = "fora do escopo da fonte"
SOURCE_UNAVAILABLE = "fonte não disponível"
NO_REFERENCE = "sem atribuição"
LEGACY_NO_REFERENCE = "sem referência"
CLASSES = ("sustentada", "parcial", "contraditória", "não sustentada", OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, NO_REFERENCE, LEGACY_NO_REFERENCE,
           "indeterminada")
NONCONCLUSIVE = {"indeterminada", OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, NO_REFERENCE, LEGACY_NO_REFERENCE}
MODEL_CLASSES = tuple(label for label in CLASSES if label not in {OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, NO_REFERENCE, LEGACY_NO_REFERENCE})
# The citation audit may also say that the located source deals with another subject.
JUDGE_CLASSES = (*MODEL_CLASSES[:4], OUTSIDE_SCOPE, "indeterminada")
QUOTE_SEGMENTS = re.compile(r"(?<=[^\W\d_])-[^\S\n]*\n\s*(?=[^\W\d_])|\s+|.[\u0300-\u036f]*")
TYPOGRAPHY = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "‑": "-", "\u00ad": None,
                          **{char: unicodedata.normalize("NFKC", char) for char in "ﬀﬁﬂﬃﬄﬅﬆ"}})
EVIDENCE_TERMS = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+|[%°±+<>=≤≥−–-]")


class Quote(BaseModel):
    chunk_id: str
    quote: str


class Part(BaseModel):
    part: str
    verdict: str


class Judgment(BaseModel):
    verdict: str
    issue_types: list[str]
    rationale: str
    evidence: list[Quote]
    recommendation: str
    needs_review: bool
    missing_information: list[str]
    parts: list[Part] = []


def normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def literal_evidence(quotes, rows, *, allow_short_source=False):
    by_id = {row["id"]: row for row in rows}
    evidence = []
    for quote in quotes[:8]:
        row = by_id.get(quote.chunk_id)
        if not row or not quote.quote.strip() or len(quote.quote) > 1800:
            continue
        positions = locate_quote(row["text"], quote.quote)
        if positions is None:
            continue
        first, last = positions
        original = row["text"][first:last]
        if len(original) < 15 and not (allow_short_source and original == row["text"].strip()):
            continue
        start = row["start"] + first
        evidence.append({"chunk_id": row["id"], "quote": original, "document": row["document"],
                         "name": row["name"], "page": row["page"], "printed": row["printed"],
                         "section": row["section"], "start": start, "end": row["start"] + last,
                         "review_required": bool(row["review"]),
                         **({"retrieval_fallback": row["retrieval_fallback"]} if row.get("retrieval_fallback") else {}),
                         **({"rerank_score": row["rerank_score"]} if "rerank_score" in row else {}),
                         **({"format": row["format"]} if row.get("format") in {"txt", "docx", "html"} else {})})
    # Unverifiable quotes are dropped; the judgment fails only when none of them can be located.
    return None if quotes and not evidence else evidence


def quote_form(text):
    pieces, ranges = [], []
    for match in QUOTE_SEGMENTS.finditer(text):
        original = match[0]
        if original.startswith("-") and "\n" in original:
            continue
        piece = " " if original.isspace() else unicodedata.normalize("NFC", original.translate(TYPOGRAPHY))
        pieces.append(piece)
        ranges.extend([match.span()] * len(piece))
    return "".join(pieces), ranges


def quote_span(text, excerpt):
    excerpt = excerpt.strip()
    if not excerpt:
        return None
    start = text.find(excerpt)
    while start >= 0:
        last = start + len(excerpt)
        if not numeric_edge(text, start, last):
            return start, last
        start = text.find(excerpt, start + 1)
    normalized, ranges = quote_form(text)
    needle = quote_form(excerpt)[0].strip()
    if not needle:
        return None
    start = normalized.find(needle)
    while start >= 0:
        end = start + len(needle)
        # A match must span entire original characters, including any expanded ligatures.
        if (start == 0 or ranges[start - 1] != ranges[start]) and (end == len(ranges) or ranges[end - 1] != ranges[end]):
            first, last = ranges[start][0], ranges[end - 1][1]
            if not numeric_edge(text, first, last):
                return first, last
        start = normalized.find(needle, start + 1)
    return None


def numeric_edge(text, first, last):
    raw = text[first:last].strip()
    if not raw:
        return False
    return ((raw[0].isdigit() and first > 0 and text[first - 1] in "0123456789.,+−-")
            or (raw[-1].isdigit() and last < len(text) and text[last].isdigit()))


def approximate_evidence(text, excerpt):
    """Allow a unique near match with the same words, numbers and comparison operators."""
    canonical, ranges = quote_form(text)
    proposed, _ = quote_form(excerpt)
    expected = [normalize(word[0]) for word in EVIDENCE_TERMS.finditer(proposed)]
    if len(expected) < 4:
        return None
    window = deque(maxlen=len(expected))
    positions = []
    for word in EVIDENCE_TERMS.finditer(canonical):
        window.append(word)
        if word[0] != expected[-1] and normalize(word[0]) != expected[-1]:
            continue
        if [normalize(item[0]) for item in window] != expected:
            continue
        first, last = window[0].start(), window[-1].end()
        if SequenceMatcher(None, canonical[first:last], proposed.strip(), autojunk=False).ratio() >= .95:
            positions.append((ranges[first][0], ranges[last - 1][1]))
            if len(positions) > 1:
                return None
    return positions[0] if positions else None


ALIGN_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def _align_tokens(text):
    """Lowercase alphanumeric runs with their offsets; ligatures and accents folded, soft hyphens dropped."""
    tokens = []
    for match in ALIGN_TOKEN.finditer(text):
        folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", match[0]).casefold())
        folded = "".join(char for char in folded if not unicodedata.combining(char))
        if folded:
            tokens.append((folded, match.start(), match.end()))
    return tokens


def aligned_evidence(text, excerpt, *, coverage=.9, max_gap=14, max_extra=.6):
    """Locate a quote in text extracted from a PDF, where line numbers, hyphenation, ligatures and two-column
    interleaving break an otherwise literal sentence.

    The quote's words must appear in the source in the same order, covering at least `coverage` of them, with
    every number present; at most `max_gap` source words may sit between two matched words and at most
    `max_extra` times the quote length in total. Returns the (start, end) span of the original source text, so
    the stored evidence is still the source's own words."""
    source = [token for token in _align_tokens(text.replace("­", ""))]
    quote = [token[0] for token in _align_tokens(excerpt.replace("­", ""))]
    if len(quote) < 6 or not source:
        return None
    # Superscript reference markers at the end of a sentence ("..., 30-32") are printed apart from it in the PDF.
    while len(quote) > 6 and quote[-1].isdigit() and len(quote[-1]) <= 3:
        quote = quote[:-1]
    numbers = {word for word in quote if any(char.isdigit() for char in word)}
    allowed_missing = int(len(quote) * (1 - coverage))
    if len(quote) >= 15:
        # Long quotes can only match their own sentence, so allow the wider gaps of two interleaved columns.
        max_gap, max_extra = max(max_gap, 24), max(max_extra, 1.5)
    best = None
    words = [token[0] for token in source]
    for begin in range(len(source)):
        if words[begin] != quote[0] and not (begin + 1 < len(source) and words[begin] + words[begin + 1] == quote[0]):
            continue
        position, matched, missing, extra, found_numbers, last = begin, 0, 0, 0, set(), None
        for word in quote:
            hit = None
            for offset in range(max_gap + 1):
                index = position + offset
                if index >= len(source):
                    break
                if words[index] == word:
                    hit = (index, index)
                    break
                # A word split by a line break ("irre-\nversible") is two source tokens.
                if index + 1 < len(source) and words[index] + words[index + 1] == word:
                    hit = (index, index + 1)
                    break
            if hit is None:
                missing += 1
                if missing > allowed_missing:
                    break
                continue
            if last is not None:
                extra += hit[0] - position
            if extra > max_extra * len(quote):
                missing = allowed_missing + 1
                break
            if any(char.isdigit() for char in word):
                found_numbers.add(word)
            first = source[begin][1] if last is None else first
            last = source[hit[1]][2]
            matched += 1
            position = hit[1] + 1
        if missing <= allowed_missing and matched and found_numbers == numbers:
            candidate = (missing, extra, first, last)
            if best is None or candidate[:2] < best[:2]:
                best = candidate
    return (best[2], best[3]) if best else None


def locate_quote(text, excerpt):
    return quote_span(text, excerpt) or approximate_evidence(text, excerpt) or aligned_evidence(text, excerpt)

"""Find a literal span in the indexed articles of the current project."""
import re

from .audit import Quote, literal_evidence
from .db import db, dump
from .library import SOURCE_KIND_SQL

MIN_WORDS = 15
WORD = re.compile(r"[^\W_]+")
QUOTED = re.compile(r'“[^”]+”|«[^»]+»|"[^"]+"')


def document_matches(project, text, documents):
    words = list(WORD.finditer(text))
    if len(words) < MIN_WORDS or not documents:
        return None
    # Every span of at least 15 words contains a seven-word anchor at an eight-word stride.
    anchors = {" ".join(word.group() for word in words[i:i + 7]) for i in range(0, len(words) - 6, 8)}
    expression = " OR ".join(f'"{anchor}"' for anchor in sorted(anchors))
    with db() as conn:
        rows = conn.execute("""SELECT c.*,d.name,p.printed,p.review FROM lexical
                            JOIN chunks c ON c.id=lexical.id JOIN documents d ON d.id=c.document
                            JOIN pages p ON p.document=d.id AND p.number=c.page
                            WHERE lexical MATCH ? AND lexical.project=? AND d.project=?
                            AND d.kind='article' AND d.status='ready' AND p.review=0
                            AND d.id IN (SELECT value FROM json_each(?)) ORDER BY bm25(lexical),c.id LIMIT 60""",
                            (expression, project, project, dump(documents))).fetchall()
    spans = [(words[i].start(), words[i + MIN_WORDS - 1].end()) for i in range(len(words) - MIN_WORDS + 1)]
    quotes = [match.span() for match in QUOTED.finditer(text)]
    needles = sorted((any(left < start and end < right for left, right in quotes), start, end,
                      " ".join(text[start:end].split())) for start, end in spans)
    quoted_match = None
    for row in rows:
        source = " ".join(row["text"].split())
        for quoted, start, end, needle in needles:
            if quoted and quoted_match:
                break
            if needle not in source:
                continue
            # Keep the original characters and offsets for the evidence viewer.
            pattern = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in needle.split()) + r"(?!\w)"
            original = re.search(pattern, row["text"])
            if not original:
                continue
            evidence = literal_evidence([Quote(chunk_id=row["id"], quote=original.group())], [dict(row)])
            if not evidence:
                continue
            overlap = {"start": start, "end": end, "excerpt": text[start:end], "words": MIN_WORDS,
                       "quoted": quoted, "source": evidence[0]}
            if not quoted:
                return overlap
            quoted_match = overlap
    return quoted_match


WORD_LAYOUT = re.compile(r"[^\W_]+(?:[-\u00ad][ \t]*\n[ \t]*[^\W_]+)*", re.UNICODE)
LINE_HYPHEN = re.compile(r"[-\u00ad][ \t]*\n[ \t]*")
LABEL = re.compile(r"(?im)^\s*(?:figura|figure|tabela|table|quadro|gráfico|fonte)\s*(?:\d+\b|:)\s*[^\n]*")
RISK_TYPES = {"coincidencia_sem_credito", "coincidencia_extensa"}


def words_at(text):
    return [(LINE_HYPHEN.sub("", match[0]).casefold(), match.start(), match.end())
            for match in WORD_LAYOUT.finditer(text)]


def shingles(text):
    values = [word for word, _, _ in words_at(text)]
    return set(zip(*(values[index:] for index in range(8))))


def excluded_sources(project, document, documents):
    import json

    with db() as conn:
        target = conn.execute("SELECT sha,metadata FROM documents WHERE id=? AND project=?",
                              (document, project)).fetchone()
        if not target:
            return []
        doi = (json.loads(target["metadata"]).get("doi") or "").casefold()
        rows = conn.execute(f"""SELECT id,name,sha,metadata FROM documents WHERE project=? AND status='ready'
                               AND id!=? AND (id IN (SELECT value FROM json_each(?)) OR (sha=? AND kind IN {SOURCE_KIND_SQL}))""",
                            (project, document, dump(documents), target["sha"])).fetchall()
        pages = conn.execute("SELECT text FROM pages WHERE document=? AND review=0 ORDER BY number", (document,))
        target_grams = shingles("\n".join(row[0] for row in pages))
        excluded = []
        for row in rows:
            data = json.loads(row["metadata"])
            if data.get("own_work"):
                reason = "trabalho_proprio"
            elif row["sha"] == target["sha"]:
                reason = "hash"
            elif doi and doi == (data.get("doi") or "").casefold():
                reason = "doi"
            else:
                pages = conn.execute("SELECT text FROM pages WHERE document=? AND review=0 ORDER BY number", (row["id"],))
                grams = shingles("\n".join(page[0] for page in pages))
                if not target_grams or len(target_grams & grams) / len(target_grams) <= .6:
                    continue
                reason = "texto"
            excluded.append({"document": row["id"], "name": data.get("title") or row["name"], "reason": reason})
    return excluded


def overlap_type(*, marked, credited, stock, words, coverage):
    if credited:
        return "citacao_direta_marcada" if marked else "citacao_literal_com_credito"
    if stock:
        return "linguagem_padrao"
    return "coincidencia_extensa" if words > 40 or coverage > 30 else "coincidencia_sem_credito"


def all_matches(project, part, documents, credits):
    from collections import defaultdict
    from difflib import SequenceMatcher
    import json
    import os

    from .execution import env_int

    text = part["text"]
    words = words_at(text)
    if len(words) < MIN_WORDS or not documents:
        return []
    excluded = [*part.get("overlap_excluded", []), *(match.span() for match in LABEL.finditer(text))]
    if part.get("content_start"):
        excluded.append((0, part["content_start"]))
    usable = [not any(left < end and start < right for left, right in excluded) for _, start, end in words]
    tokens = [word if allowed else f"#{index}" for index, ((word, _, _), allowed) in enumerate(zip(words, usable))]
    anchors = {" ".join(tokens[i:i + 7]) for i in range(0, len(words) - 6, 8) if all(usable[i:i + 7])}
    if not anchors:
        return []
    query = " OR ".join(f'"{anchor}"' for anchor in sorted(anchors))
    with db() as conn:
        rows = conn.execute("""SELECT c.*,d.name,d.format,p.printed,p.review FROM lexical
                            JOIN chunks c ON c.id=lexical.id JOIN documents d ON d.id=c.document
                            JOIN pages p ON p.document=d.id AND p.number=c.page
                            WHERE lexical MATCH ? AND lexical.project=? AND d.project=?
                            AND d.status='ready' AND p.review=0
                            AND d.id IN (SELECT value FROM json_each(?)) ORDER BY bm25(lexical),c.id LIMIT ?""",
                            (query, project, project, dump(documents), env_int("LITERAL_CANDIDATES", 60, high=500))).fetchall()
    quotes = [*part.get("overlap_quotes", []), *(match.span() for match in QUOTED.finditer(text))]
    try:
        configured = json.loads(os.environ.get("LITERAL_STANDARD_PHRASES", "[]"))
    except ValueError:
        configured = []
    standard = [" ".join(word for word, _, _ in words_at(phrase)) for phrase in configured if isinstance(phrase, str)] if isinstance(configured, list) else []
    matches = defaultdict(list)
    locations = set()
    for row in rows:
        source = words_at(row["text"])
        comparison = SequenceMatcher(None, tokens, [word for word, _, _ in source], autojunk=False)
        for first, second, length in comparison.get_matching_blocks():
            if length < MIN_WORDS:
                continue
            start, end = words[first][1], words[first + length - 1][2]
            source_start, source_end = source[second][1], source[second + length - 1][2]
            location = (row["document"], row["page"], row["start"] + source_start, start, end)
            if location in locations:
                continue
            evidence = literal_evidence([Quote(chunk_id=row["id"], quote=row["text"][source_start:source_end])], [dict(row)])
            if evidence:
                locations.add(location)
                matches[start, end].append((length, evidence[0], " ".join(tokens[first:first + length])))
    result = []
    for (start, end), sources in sorted(matches.items()):
        credited = credits(start, end)
        quoted = any(left <= start and end <= right for left, right in quotes)
        common = len({source["document"] for (left, right), candidates in matches.items() if left <= start and end <= right
                      for _, source, _ in candidates}) >= 3
        for length, source, phrase in sources:
            coverage = round(100 * length / max(1, part.get("overlap_paragraph_words") or sum(usable)), 1)
            kind = overlap_type(marked=quoted, credited=source["document"] in credited,
                                stock=common or any(item and phrase in item for item in standard),
                                words=length, coverage=coverage)
            result.append({"start": start, "end": end, "excerpt": text[start:end], "words": length, "coverage": coverage,
                           "quoted": quoted, "type": kind, "risk": kind in RISK_TYPES, "source": source})
    return result

"""Find a literal span in the indexed articles of the current project."""
import re

from .audit import Quote, literal_evidence
from .db import db, dump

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

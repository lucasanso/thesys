"""Secondary sources: a thesis, a dissertation or a draft of the text under audit kept in the library as an article.

A thesis paraphrases dozens of articles, so in the attribution of an uncited claim it takes the place of the primary
source, and a draft of the audited text confirms itself (docs/analise-arquitetura-nota-10.md, 4.2.2). They are left
out of that attribution, unless the claim names them; a citation that points to one still resolves to it.

A document is secondary when its name says so, or when it is written in Portuguese and cites in the ABNT author-date
form ("(SILVA et al., 2020)") at least SECONDARY_DENSITY times per thousand words: in the Tese library the thesis
reaches 2.0 and the draft 0.91, while no article goes above 0.37 and articles in English do not use the form.
"""
import os
import re
import sqlite3
from functools import lru_cache

from .db import db

NAME = re.compile(r"(?i)(?<![^\W\d_])(tese|disserta[çc][ãa]o|thesis|dissertation|monografia|tcc)(?![^\W\d_])")
UPPER = "A-ZÁÉÍÓÚÂÊÔÃÕÇÜ"
ABNT = re.compile(rf"\(([{UPPER}]{{2,}}[{UPPER}\- ]*(?:\s+et\s+al\.?)?(?:;\s*[{UPPER}]{{2,}}[^,()]*)*),\s*(?:19|20)\d\d[a-z]?\)")
PORTUGUESE = re.compile(r"(?i)(?<![^\W\d_])(que|não|para|com|uma|dos|das)(?![^\W\d_])")


def density():
    return float(os.environ.get("SECONDARY_DENSITY", "0.8"))


def is_secondary(name, text):
    if NAME.search(name or ""):
        return True
    words = len(text.split())
    if words < 500 or len(PORTUGUESE.findall(text)) / words < .02:
        return False
    return 1000 * len(ABNT.findall(text)) / words >= density()


@lru_cache(maxsize=8192)
def secondary_document(document, name=""):
    if NAME.search(name or ""):
        return True
    try:
        with db() as conn:
            text = " ".join(row[0] for row in conn.execute("SELECT text FROM chunks WHERE document=?", (document,)))
    except sqlite3.Error:
        return False
    return is_secondary(name, text)


def primary_sources(corpus):
    """The ids of the corpus without its secondary sources; all of them when every one is secondary."""
    if os.environ.get("UNCITED_SECONDARY", "0") == "1":
        return [item["id"] for item in corpus]
    primary = [item["id"] for item in corpus if not secondary_document(item["id"], item.get("name") or "")]
    return primary or [item["id"] for item in corpus]

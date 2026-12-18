"""R-10 / O-04: completes missing title, authors, year and DOI from open metadata (Crossref, OpenAlex).

- Off unless OPEN_METADATA=1 (only public bibliographic identifiers leave the machine: the DOI or the title).
- Every answer is kept in the local table open_metadata, so the same work is never asked twice; a JSONL dump
  (OpenAlex works or Crossref items) can be loaded with `python -m thesys.open_metadata load dump.jsonl` to run
  fully offline. `python -m thesys.open_metadata refresh <project>` completes documents imported earlier.
- Never overwrites a field the researcher edited (metadata["edited"]) nor a field the PDF already gave.
- Records where each field came from in metadata["field_origin"] (pdf, crossref, openalex, manual).
"""
import json
import os
import re
import sys
import unicodedata

import httpx

from .db import db

DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
FIELDS = ("title", "authors", "year", "doi")
SCHEMA = "CREATE TABLE IF NOT EXISTS open_metadata (key TEXT PRIMARY KEY, source TEXT NOT NULL, payload TEXT NOT NULL)"


def enabled():
    return os.environ.get("OPEN_METADATA", "0") == "1"


def normalized_title(title):
    text = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def same_title(found, extracted):
    """Equal titles, or a title the extractor cut or merged with a subtitle (very close and long enough)."""
    import difflib
    a, b = normalized_title(found), normalized_title(extracted)
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) >= 40 and (a.startswith(b) or b.startswith(a))):
        return True
    return min(len(a), len(b)) >= 30 and difflib.SequenceMatcher(None, a, b).ratio() >= .92


def _cached(key):
    with db() as conn:
        conn.execute(SCHEMA)
        row = conn.execute("SELECT source, payload FROM open_metadata WHERE key=?", (key,)).fetchone()
    return (row[0], json.loads(row[1])) if row else None


def _store(key, source, record):
    with db() as conn:
        conn.execute(SCHEMA)
        conn.execute("INSERT OR REPLACE INTO open_metadata(key,source,payload) VALUES (?,?,?)",
                     (key, source, json.dumps(record, ensure_ascii=False)))


def from_openalex(work):
    authors = "; ".join(a.get("author", {}).get("display_name", "") for a in work.get("authorships") or []
                        if a.get("author", {}).get("display_name"))
    doi = (work.get("doi") or "").removeprefix("https://doi.org/")
    return {"title": work.get("display_name") or work.get("title") or "", "authors": authors,
            "year": work.get("publication_year"), "doi": doi or None}


def from_crossref(item):
    names = []
    for author in item.get("author") or []:
        name = " ".join(part for part in (author.get("given"), author.get("family")) if part) or author.get("name", "")
        if name:
            names.append(name)
    year = None
    for field in ("issued", "published-print", "published-online"):
        parts = (item.get(field) or {}).get("date-parts") or [[None]]
        if parts and parts[0] and isinstance(parts[0][0], int):
            year = parts[0][0]
            break
    return {"title": (item.get("title") or [""])[0], "authors": "; ".join(names), "year": year,
            "doi": item.get("DOI")}


def fetch(doi=None, title=None):
    """A record {title, authors, year, doi} and its source, from the local table first."""
    key = ("doi:" + doi.casefold()) if doi else ("title:" + normalized_title(title))
    if key in {"doi:", "title:"}:
        return None, None
    saved = _cached(key)
    if saved:
        return saved[1], saved[0]
    record, source = None, None
    headers = {"User-Agent": "Thesys/0.1 (open metadata)"}
    try:
        if doi:
            response = httpx.get("https://api.openalex.org/works/doi:" + doi, timeout=8, headers=headers)
            if response.status_code == 200:
                record, source = from_openalex(response.json()), "openalex"
            else:
                response = httpx.get("https://api.crossref.org/works/" + doi, timeout=8, headers=headers)
                if response.status_code == 200:
                    record, source = from_crossref(response.json()["message"]), "crossref"
        elif title and len(normalized_title(title)) >= 20:
            response = httpx.get("https://api.openalex.org/works", timeout=8, headers=headers,
                                 params={"search": title[:300], "per-page": 3})
            if response.status_code == 200:
                for work in response.json().get("results", []):
                    candidate = from_openalex(work)
                    if same_title(candidate["title"], title):
                        record, source = candidate, "openalex"
                        break
    except (httpx.HTTPError, ValueError, KeyError):
        return None, None
    if record:
        _store(key, source, record)
    return record, source


def complete(metadata, text=""):
    """Fills only the missing, non-edited fields. Returns a new metadata dict."""
    if not enabled():
        return metadata
    edited = set(metadata.get("edited") or ())
    origin = dict(metadata.get("field_origin") or {})
    for field in FIELDS:
        if metadata.get(field) and field not in origin:
            origin[field] = "manual" if field in edited else "pdf"
    if all(metadata.get(field) for field in FIELDS) and metadata.get("registry"):
        return {**metadata, "field_origin": origin}
    doi = metadata.get("doi") or next(iter(DOI.findall(text[:6000])), None)
    record, source = fetch(doi=doi.rstrip(".,;)") if doi else None, title=None if doi else metadata.get("title"))
    if not record:
        return {**metadata, "field_origin": origin}
    updated = dict(metadata)
    for field in FIELDS:
        if not updated.get(field) and field not in edited and record.get(field):
            updated[field] = record[field]
            origin[field] = source
    updated["field_origin"] = origin
    # The registry's authors and year are kept beside the extracted ones: the PDF reader sometimes drops the first
    # author or reads the affiliations, and citation matching looks at both (citations.author_lists).
    updated["registry"] = {"authors": record.get("authors") or "", "year": record.get("year"), "source": source}
    return updated


def load(path):
    """Loads a JSONL dump of OpenAlex works or Crossref items into the local table (offline use)."""
    count = 0
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            item = json.loads(line)
            record, source = (from_openalex(item), "openalex") if "authorships" in item else (from_crossref(item), "crossref")
            if record.get("doi"):
                _store("doi:" + record["doi"].casefold(), source, record)
            if record.get("title"):
                _store("title:" + normalized_title(record["title"]), source, record)
            count += 1
    return count


def refresh(project):
    """Completes the stored metadata of a project's ready articles (documents imported before OPEN_METADATA=1)."""
    from .db import dump
    changed = 0
    with db() as conn:
        rows = conn.execute("SELECT id, metadata FROM documents WHERE project=? AND kind='article' AND status='ready'",
                            (project,)).fetchall()
    for document, raw in rows:
        metadata = json.loads(raw or "{}")
        with db() as conn:
            first = conn.execute("SELECT group_concat(substr(text,1,3000), char(10)) FROM pages WHERE document=? AND number<=2",
                                 (document,)).fetchone()[0] or ""
        updated = complete(metadata, first)
        if updated != metadata:
            with db() as conn:
                conn.execute("UPDATE documents SET metadata=? WHERE id=?", (dump(updated), document))
            changed += 1
    return changed, len(rows)


if __name__ == "__main__":
    if sys.argv[1:2] == ["load"] and len(sys.argv) == 3:
        print("registros carregados:", load(sys.argv[2]))
    elif sys.argv[1:2] == ["refresh"] and len(sys.argv) == 3:
        print("documentos atualizados: %d de %d" % refresh(sys.argv[2]))
    else:
        sys.exit(__doc__)

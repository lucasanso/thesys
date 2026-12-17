"""Rebuild the configured Qdrant collection from the canonical SQLite chunks."""
import argparse
import fcntl
import json
import os
import subprocess
import sys

from .db import DATA, db, document_pages, dump, identifier, initialize, original
from .library import INDEXED_KIND_SQL
from .retrieval import index_summary, COLLECTION, chunks as split_chunks, clear_vectors, index_texts, index_vectors, vector_client


def merge_metadata(values, found, *, replace=False):
    """Fill the missing fields; with replace, also take the extractor's title, authors and year, except edited fields."""
    values = dict(values)
    edited = set(values.get("edited") or ())
    if "year" in edited:
        edited.add("years")
    for field in ("title", "authors", "year", "years", "doi"):
        overwrite = replace and field != "doi" and field not in edited
        if found.get(field) and (not values.get(field) or overwrite):
            values[field] = found[field]
        elif overwrite and field == "years":
            values.pop("years", None)
    return values


def refresh_layout(project=None, *, metadata=False):
    """Refresh layout hints and fill missing metadata; with metadata=True, also replace the automatically
    extracted title, authors and year by the current extractor's values, except the fields a person edited."""
    from .worker import extract_pdf

    with db() as conn:
        documents = conn.execute("""SELECT id,project FROM documents WHERE format='pdf' AND status='ready'
                                    AND (? IS NULL OR project=?) ORDER BY project,id""", (project, project)).fetchall()
    refreshed = 0
    for document in documents:
        path = original(document["project"], document["id"], "pdf")
        try:
            extraction = extract_pdf(path, lambda: None)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"PDF {document['id']}: {type(error).__name__}.", file=sys.stderr)
            continue
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            stored = conn.execute("SELECT metadata FROM documents WHERE id=? AND status='ready'", (document["id"],)).fetchone()
            if not stored:
                continue
            canonical = dict(conn.execute("SELECT number,text FROM pages WHERE document=?", (document["id"],)).fetchall())
            conn.executemany("INSERT OR REPLACE INTO page_features VALUES (?,?,?)", [
                (document["id"], page["number"], dump(page["features"])) for page in extraction["pages"]
                if page.get("features") and canonical.get(page["number"]) == page["text"]
            ])
            values = json.loads(stored[0])
            values = merge_metadata(values, extraction["metadata"], replace=metadata)
            conn.execute("UPDATE documents SET metadata=? WHERE id=?", (dump(values), document["id"]))
            refreshed += 1
    return refreshed, len(documents) - refreshed


def vector_count(project, document):
    from qdrant_client import models
    client = vector_client()
    if not client.collection_exists(COLLECTION):
        return 0
    return client.count(COLLECTION, exact=True, count_filter=models.Filter(must=[
        models.FieldCondition(key="project", match=models.MatchValue(value=project)),
        models.FieldCondition(key="document", match=models.MatchValue(value=document))])).count


def rechunk(document):
    """Split the stored pages again, so documents indexed before a chunking fix gain the missing passages."""
    with db() as conn:
        pages = document_pages(conn, document["id"])
        if not pages:
            return False
        pieces = list(split_chunks(pages))
        stored = {(row["page"], row["start"], row["end"], row["section"], row["text"]): row["id"]
                  for row in conn.execute("SELECT * FROM chunks WHERE document=? ORDER BY page,start", (document["id"],))}
        if set(stored) == {(page, start, end, section, text) for page, section, start, end, text in pieces}:
            return False
        rows = [(stored.get((page, start, end, section, text)) or identifier(), document["id"], page, section, start, end, text)
                for page, section, start, end, text in pieces]
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM lexical WHERE project=? AND id IN (SELECT id FROM chunks WHERE document=?)",
                     (document["project"], document["id"]))
        conn.execute("DELETE FROM chunks WHERE document=?", (document["id"],))
        conn.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", rows)
        conn.executemany("INSERT INTO lexical VALUES (?,?,?)", [(row[0], document["project"], row[-1]) for row in rows])
    return True


def rebuild(project=None, *, again=False):
    with db() as conn:
        if project and not conn.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise ValueError("Projeto não encontrado.")
        documents = conn.execute(f"""SELECT id,project,metadata,
                                    NOT EXISTS (SELECT 1 FROM chunks WHERE document=d.id) AS unindexed
                                    FROM documents d WHERE kind IN {INDEXED_KIND_SQL} AND status='ready'
                                    AND (? IS NULL OR project=?) ORDER BY project,id""", (project, project)).fetchall()
    chunks = 0
    for document in documents:
        changed = rechunk(document) if again or document["unindexed"] else True
        with db() as conn:
            rows = [tuple(row) for row in conn.execute("SELECT * FROM chunks WHERE document=? ORDER BY page,start", (document["id"],))]
            pages = document_pages(conn, document["id"])
        texts = list(index_texts(rows, json.loads(document["metadata"]), pages))
        with db() as conn:
            current = dict(conn.execute("SELECT id,text FROM lexical WHERE project=? AND id IN (SELECT id FROM chunks WHERE document=?)",
                                        (document["project"], document["id"])).fetchall())
        changed = changed or any(current.get(row[0]) != text for row, text in zip(rows, texts))
        if os.environ.get("QDRANT_URL") and (changed or vector_count(document["project"], document["id"]) != len(rows)):
            clear_vectors(document["project"], document["id"], current_only=True)
            index_vectors(document["project"], document["id"], rows, texts=texts)
        with db() as conn:
            index_summary(conn, document["project"], document["id"], json.loads(document["metadata"]), pages)
            conn.executemany("UPDATE lexical SET text=? WHERE id=? AND project=?",
                             [(value, row[0], document["project"]) for row, value in zip(rows, texts)])
        chunks += len(rows)
    return len(documents), chunks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="ID local do projeto. Por padrão, reconstrói todos os projetos.")
    parser.add_argument("--refresh-layout", action="store_true",
                        help="Extrai a estrutura dos PDFs existentes e reconstrói também o índice lexical.")
    parser.add_argument("--refresh-metadata", action="store_true",
                        help="Como --refresh-layout, e também recalcula título, autores e ano dos artigos, "
                             "preservando os campos editados pelo pesquisador.")
    parser.add_argument("--rechunk", action="store_true",
                        help="Refaz também a divisão em trechos a partir das páginas salvas.")
    args = parser.parse_args()
    args.refresh_layout = args.refresh_layout or args.refresh_metadata
    if not os.environ.get("QDRANT_URL") and not args.refresh_layout:
        parser.error("Configure QDRANT_URL para reconstruir os vetores.")
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (DATA / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "Pare o worker da aplicação antes de reconstruir o índice.\n")
        initialize()
        try:
            if args.refresh_layout:
                refreshed, failures = refresh_layout(args.project, metadata=args.refresh_metadata)
                print(f"Estrutura revisitada: {refreshed} PDFs processados, {failures} indisponíveis.")
            documents, chunks = rebuild(args.project, again=args.rechunk)
        except ValueError as error:
            parser.error(str(error))
    print(f"Índice atualizado: {documents} artigos e {chunks} trechos.")
    if args.refresh_layout and failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

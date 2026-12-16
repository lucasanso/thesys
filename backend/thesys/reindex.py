"""Rebuild the configured Qdrant collection from the canonical SQLite chunks."""
import argparse
import fcntl
import json
import os
import subprocess
import sys

from .db import DATA, db, document_pages, dump, initialize, original
from .retrieval import index_texts, index_vectors


def refresh_layout(project=None):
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
            metadata = conn.execute("SELECT metadata FROM documents WHERE id=? AND status='ready'", (document["id"],)).fetchone()
            if not metadata:
                continue
            canonical = dict(conn.execute("SELECT number,text FROM pages WHERE document=?", (document["id"],)).fetchall())
            conn.executemany("INSERT OR REPLACE INTO page_features VALUES (?,?,?)", [
                (document["id"], page["number"], dump(page["features"])) for page in extraction["pages"]
                if page.get("features") and canonical.get(page["number"]) == page["text"]
            ])
            values = json.loads(metadata[0])
            for field in ("title", "authors", "year", "doi"):
                if not values.get(field) and extraction["metadata"].get(field):
                    values[field] = extraction["metadata"][field]
            conn.execute("UPDATE documents SET metadata=? WHERE id=?", (dump(values), document["id"]))
            refreshed += 1
    return refreshed, len(documents) - refreshed


def rebuild(project=None):
    with db() as conn:
        if project and not conn.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise ValueError("Projeto não encontrado.")
        documents = conn.execute("""SELECT id,project,metadata FROM documents WHERE kind='article' AND status='ready'
                                    AND (? IS NULL OR project=?) ORDER BY project,id""", (project, project)).fetchall()
    chunks = 0
    for document in documents:
        with db() as conn:
            rows = [tuple(row) for row in conn.execute("SELECT * FROM chunks WHERE document=? ORDER BY page,start", (document["id"],))]
            pages = document_pages(conn, document["id"])
        texts = list(index_texts(rows, json.loads(document["metadata"]), pages))
        index_vectors(document["project"], document["id"], rows, texts=texts)
        with db() as conn:
            conn.executemany("UPDATE lexical SET text=? WHERE id=? AND project=?",
                             [(value, row[0], document["project"]) for row, value in zip(rows, texts)])
        chunks += len(rows)
    return len(documents), chunks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="ID local do projeto. Por padrão, reconstrói todos os projetos.")
    parser.add_argument("--refresh-layout", action="store_true",
                        help="Extrai a estrutura dos PDFs existentes e reconstrói também o índice lexical.")
    args = parser.parse_args()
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
                refreshed, failures = refresh_layout(args.project)
                print(f"Estrutura revisitada: {refreshed} PDFs processados, {failures} indisponíveis.")
            documents, chunks = rebuild(args.project)
        except ValueError as error:
            parser.error(str(error))
    print(f"Índice atualizado: {documents} artigos e {chunks} trechos.")
    if args.refresh_layout and failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

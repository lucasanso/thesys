"""Rebuild the configured Qdrant collection from the canonical SQLite chunks."""
import argparse
import fcntl
import os

from .db import DATA, db, identifier, initialize
from .retrieval import chunks as split_chunks, clear_vectors, index_vectors


def rechunk(document):
    """Split the stored pages again, so documents indexed before a chunking fix gain the missing passages."""
    with db() as conn:
        pages = [dict(row) for row in conn.execute(
            "SELECT number, text, review, printed FROM pages WHERE document=? ORDER BY number", (document["id"],))]
        if not pages:
            return
        rows = [(identifier(), document["id"], *chunk) for chunk in split_chunks(pages)]
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM lexical WHERE project=? AND id IN (SELECT id FROM chunks WHERE document=?)",
                     (document["project"], document["id"]))
        conn.execute("DELETE FROM chunks WHERE document=?", (document["id"],))
        conn.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", rows)
        conn.executemany("INSERT INTO lexical VALUES (?,?,?)", [(row[0], document["project"], row[-1]) for row in rows])
    clear_vectors(document["project"], document["id"])


def rebuild(project=None, *, again=False):
    with db() as conn:
        if project and not conn.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise ValueError("Projeto não encontrado.")
        documents = conn.execute("""SELECT id,project FROM documents WHERE kind='article' AND status='ready'
                                    AND (? IS NULL OR project=?) ORDER BY project,id""", (project, project)).fetchall()
    chunks = 0
    for document in documents:
        if again:
            rechunk(document)
        with db() as conn:
            rows = conn.execute("SELECT * FROM chunks WHERE document=? ORDER BY page,start", (document["id"],)).fetchall()
        index_vectors(document["project"], document["id"], [tuple(row) for row in rows])
        chunks += len(rows)
    return len(documents), chunks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="ID local do projeto. Por padrão, reconstrói todos os projetos.")
    parser.add_argument("--rechunk", action="store_true",
                        help="Refaz também a divisão em trechos a partir das páginas salvas.")
    args = parser.parse_args()
    if not os.environ.get("QDRANT_URL"):
        parser.error("Configure QDRANT_URL para reconstruir os vetores.")
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (DATA / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "Pare o worker da aplicação antes de reconstruir o índice.\n")
        initialize()
        try:
            documents, chunks = rebuild(args.project, again=args.rechunk)
        except ValueError as error:
            parser.error(str(error))
    print(f"Índice atualizado: {documents} artigos e {chunks} trechos.")


if __name__ == "__main__":
    main()

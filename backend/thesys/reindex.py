"""Rebuild the configured Qdrant collection from the canonical SQLite chunks."""
import argparse
import fcntl
import os

from .db import DATA, db, identifier, initialize
from .retrieval import COLLECTION, chunks as split_chunks, clear_vectors, index_vectors, vector_client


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
        pages = [dict(row) for row in conn.execute(
            "SELECT number, text, review, printed FROM pages WHERE document=? ORDER BY number", (document["id"],))]
        if not pages:
            return False
        pieces = list(split_chunks(pages))
        stored = [tuple(row) for row in conn.execute(
            "SELECT page, start, end FROM chunks WHERE document=? ORDER BY page, start", (document["id"],))]
        if stored == [(page, start, end) for page, _, start, end, _ in pieces]:
            return False
        rows = [(identifier(), document["id"], *chunk) for chunk in pieces]
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM lexical WHERE project=? AND id IN (SELECT id FROM chunks WHERE document=?)",
                     (document["project"], document["id"]))
        conn.execute("DELETE FROM chunks WHERE document=?", (document["id"],))
        conn.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", rows)
        conn.executemany("INSERT INTO lexical VALUES (?,?,?)", [(row[0], document["project"], row[-1]) for row in rows])
    clear_vectors(document["project"], document["id"])
    return True


def rebuild(project=None, *, again=False):
    with db() as conn:
        if project and not conn.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise ValueError("Projeto não encontrado.")
        documents = conn.execute("""SELECT id,project FROM documents WHERE kind='article' AND status='ready'
                                    AND (? IS NULL OR project=?) ORDER BY project,id""", (project, project)).fetchall()
    chunks = 0
    for position, document in enumerate(documents, 1):
        changed = rechunk(document) if again else True
        with db() as conn:
            rows = conn.execute("SELECT * FROM chunks WHERE document=? ORDER BY page,start", (document["id"],)).fetchall()
        # With --rechunk, an article whose passages did not change and whose vectors are complete is skipped:
        # only the articles the chunking fix affected are embedded again.
        if not changed and vector_count(document["project"], document["id"]) == len(rows):
            continue
        print(f"[{position}/{len(documents)}] {document['id']}: {len(rows)} trechos", flush=True)
        clear_vectors(document["project"], document["id"])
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
    print(f"Índice conferido: {documents} artigos; {chunks} trechos recalculados.")


if __name__ == "__main__":
    main()

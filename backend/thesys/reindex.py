"""Rebuild the configured Qdrant collection from the canonical SQLite chunks."""
import argparse
import fcntl
import os

from .db import DATA, db, initialize
from .retrieval import index_vectors


def rebuild(project=None):
    with db() as conn:
        if project and not conn.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise ValueError("Projeto não encontrado.")
        documents = conn.execute("""SELECT id,project FROM documents WHERE kind='article' AND status='ready'
                                    AND (? IS NULL OR project=?) ORDER BY project,id""", (project, project)).fetchall()
    chunks = 0
    for document in documents:
        with db() as conn:
            rows = conn.execute("SELECT * FROM chunks WHERE document=? ORDER BY page,start", (document["id"],)).fetchall()
        index_vectors(document["project"], document["id"], [tuple(row) for row in rows])
        chunks += len(rows)
    return len(documents), chunks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="ID local do projeto. Por padrão, reconstrói todos os projetos.")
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
            documents, chunks = rebuild(args.project)
        except ValueError as error:
            parser.error(str(error))
    print(f"Índice atualizado: {documents} artigos e {chunks} trechos.")


if __name__ == "__main__":
    main()

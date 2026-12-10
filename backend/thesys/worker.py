import fcntl
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from .audit import audit_claim, draft_claims, split_thesis
from .db import DATA, db, dump, identifier, initialize, original
from .llm import PROMPT_VERSION, Paused, model
from .retrieval import chunks, clear_vectors, index_vectors
from .structure import enrich

LOG = logging.getLogger(__name__)


def take(table):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        record = conn.execute(f"SELECT * FROM {table} WHERE status='queued' ORDER BY created,id LIMIT 1").fetchone()
        if record:
            conn.execute(f"UPDATE {table} SET status='running',error=NULL WHERE id=?", (record["id"],))
            return dict(record)
    return None


def ingest(doc):
    doc_id, project = doc["id"], doc["project"]
    source = original(project, doc_id, doc["format"])
    bibliography = ""
    if doc["format"] == "pdf":
        env = {key: os.environ[key] for key in ("PATH", "LANG", "TESSDATA_PREFIX", "OCR_ENABLED") if key in os.environ}
        output = subprocess.run([sys.executable, "-m", "thesys.pdf", str(source)], env=env,
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=150, check=True)
        extracted = json.loads(output.stdout)
        metadata, bibliography = enrich(source, doc_id)
        extracted["metadata"].update(metadata)
    else:
        extracted = {"pages": [{"number": 1, "text": source.read_text(), "review": False, "printed": None}],
                     "metadata": {"title": doc["name"], "authors": "", "year": None, "doi": None, "pages": 1,
                                  "review_pages": []}}
    pages = extracted["pages"]
    rows = [(identifier(), doc_id, *chunk) for chunk in chunks(pages)] if doc["kind"] == "article" else []
    if doc["kind"] == "article":
        clear_vectors(project, doc_id)
        index_vectors(project, doc_id, rows)
    with db() as conn:
        conn.execute("DELETE FROM lexical WHERE project=? AND id IN (SELECT id FROM chunks WHERE document=?)",
                     (project, doc_id))
        conn.execute("DELETE FROM chunks WHERE document=?", (doc_id,))
        conn.execute("DELETE FROM pages WHERE document=?", (doc_id,))
        conn.execute("DELETE FROM bibliographies WHERE document=?", (doc_id,))
        if bibliography:
            conn.execute("INSERT INTO bibliographies VALUES (?,?)", (doc_id, bibliography))
        conn.executemany("INSERT INTO pages VALUES (?,?,?,?,?)", [
            (doc_id, p["number"], p["text"], p["printed"], p["review"]) for p in pages
        ])
        conn.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", rows)
        conn.executemany("INSERT INTO lexical VALUES (?,?,?)", [(row[0], project, row[-1]) for row in rows])
        conn.execute("UPDATE documents SET status='ready',metadata=? WHERE id=?",
                     (dump(extracted["metadata"]), doc_id))


def audit(run):
    if run["prompt"] != PROMPT_VERSION or run["model"] != model():
        raise Paused("A configuração do modelo ou do prompt mudou. Use a configuração original ou crie nova auditoria.")
    for field in ("scope", "corpus"):
        run[field] = json.loads(run[field])
    with db() as conn:
        pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (run["document"],)).fetchall()
    parts, detected = split_thesis(pages, run["scope"])
    run["bibliography"] = "\n".join([run["bibliography"], detected]).strip()
    if not parts:
        raise Paused("Nenhum trecho extraível encontrado no escopo. Confira o capítulo, páginas ou OCR.")
    with db() as conn:
        conn.execute("UPDATE audits SET total=? WHERE id=?", (len(parts), run["id"]))
    for index in range(run["next_part"], len(parts)):
        with db() as conn:
            state = conn.execute("SELECT status FROM audits WHERE id=?", (run["id"],)).fetchone()
            if not state or state[0] != "running":
                return
        part = parts[index]
        results = [audit_claim(run, claim) for claim in draft_claims(run, part)]
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = conn.execute("SELECT status FROM audits WHERE id=?", (run["id"],)).fetchone()
            if not state or state[0] != "running":
                return
            conn.executemany("INSERT OR IGNORE INTO results(audit,claim_id,part,payload) VALUES (?,?,?,?)",
                             [(run["id"], result["claim_id"], index, dump(result)) for result in results])
            conn.execute("UPDATE audits SET next_part=?,updated=CURRENT_TIMESTAMP WHERE id=?", (index + 1, run["id"]))
    with db() as conn:
        conn.execute("UPDATE audits SET status='completed',updated=CURRENT_TIMESTAMP WHERE id=? AND status='running'",
                     (run["id"],))


def process_once():
    for table, handler in (("audits", audit), ("documents", ingest)):
        record = take(table)
        if not record:
            continue
        try:
            handler(record)
        except Paused as reason:
            with db() as conn:
                conn.execute(f"UPDATE {table} SET status='paused',error=? WHERE id=? AND status='running'",
                             (str(reason), record["id"]))
        except Exception as failure:
            LOG.error("Job failure table=%s id=%s type=%s", table, record["id"], type(failure).__name__)
            message = ("Não foi possível extrair ou indexar o documento." if table == "documents"
                       else "Falha de processamento. Retome após verificar a configuração.")
            with db() as conn:
                conn.execute(f"UPDATE {table} SET status='failed',error=? WHERE id=? AND status='running'",
                             (message, record["id"]))
        return True
    return False


def main():
    initialize()
    lock = Path(DATA / "worker.lock").open("w")
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with db() as conn:
            conn.execute("UPDATE documents SET status='queued' WHERE status='running'")
            conn.execute("UPDATE audits SET status='queued' WHERE status='running'")
        while True:
            if not process_once():
                time.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()

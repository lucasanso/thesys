import json
import logging
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Event, Lock, Thread
from pathlib import Path

from .audit import audit_claim, draft_claims, split_thesis
from .chat_answers import process_chat_job
from .chat_sources import docx_sections
from .citations import bibliography_catalog, citation_attribution, institution_scope, resolve_sources
from .comparison import VERSION as COMPARISON_VERSION, comparison_finding, source_batches
from .db import DATA, chat_source_lock, db, document_pages, dump, identifier, initialize, original
from .deep_analysis import VERSION as DEEP_VERSION, analyze_claim
from .language import identify_language
from .llm import (PROMPT_VERSION, Paused, ProviderWaiting, RetryLater, TechnicalFailure, check_provider,
                  digest, inference_identity, model, provider_check_fingerprint, stage_identity)
from . import filelock, open_metadata
from . import provider_recovery
from .library import INDEXED_KINDS, html_text
from .execution import claim_context, concurrency, env_int, save_terminal, step, transition
from .findings import indeterminate
from .literal_overlap import all_matches, excluded_sources
from .ocr_contract import ROCM_OCR_FAILED
from .retrieval import chunks, clear_vectors, index_summary, index_texts, index_vectors
from .structure import enrich
from .telemetry import collect

from .runlog import JOB, setup as setup_logging

LOG = logging.getLogger(__name__)


class DocumentCancelled(Exception):
    pass


class RocmPdfFailure(Exception):
    pass


def take(table):
    with db() as conn:
        error_code = ",error_code=NULL" if table == "audits" else ""
        # Each answer reads the turns before it, so a conversation never has two questions running.
        free = (" AND session NOT IN (SELECT session FROM chat_jobs WHERE status='running')" if table == "chat_jobs" else "")
        record = conn.execute(f"""UPDATE {table} SET status='running',error=NULL{error_code} WHERE id=(
                               SELECT id FROM {table} WHERE status='queued'{free} ORDER BY created,id LIMIT 1)
                               RETURNING *""").fetchone()
        if record and table == "audits":
            transition(conn, record["id"], "running", "segmentacao")
        return dict(record) if record else None


def ensure_document_running(conn, document):
    if not conn.execute("SELECT 1 FROM documents WHERE id=? AND status='running'", (document,)).fetchone():
        raise DocumentCancelled


def extract_pdf(source, checkpoint):
    env = {key: os.environ[key] for key in ("PATH", "LANG", "TESSDATA_PREFIX", "OCR_ENABLED", "OCR_ROCM_URL",
                                            "PDF_ADDRESS_SPACE", "PDF_LAYOUT_PROVIDER", "PDF_LAYOUT_FP16",
                                            # GPU access for the layout models (WSL: /dev/dxg through librocdxg)
                                            "HSA_ENABLE_DXG_DETECTION", "LD_LIBRARY_PATH", "HOME",
                                            "ORT_MIGRAPHX_CACHE_PATH", "ORT_MIGRAPHX_MODEL_CACHE_PATH")
           if key in os.environ}
    # OCR_ROCM_URL sends scanned pages to the GPU OCR service (OCR_ENABLED only controls the CPU fallback).
    rocm = bool(env.get("OCR_ROCM_URL", "").strip())
    timeout = 3600 if rocm else 150
    command = [sys.executable, "-m", "thesys.pdf", str(source)]
    with subprocess.Popen(command, env=env, cwd=Path(__file__).resolve().parents[1],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        deadline = time.monotonic() + timeout
        try:
            while True:
                checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if rocm:
                        raise RocmPdfFailure("O PDF excedeu o tempo de processamento no perfil AMD. Divida o PDF e tente novamente.")
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if rocm and process.returncode == ROCM_OCR_FAILED:
            raise RocmPdfFailure("OCR AMD indisponível. Verifique se o serviço ROCm reconhece a GPU e reprocesse o PDF.")
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
    return json.loads(stdout)


class Prefetch:
    """Extracts the next queued PDFs on the CPU while the current one is embedded on the GPU (INGEST_PREFETCH).

    It only reads the queue (documents stay 'queued'); ingest() takes a finished extraction when the file's hash
    still matches, otherwise it extracts again. A failed prefetch is dropped and the normal path reports the error."""

    def __init__(self, workers):
        from concurrent.futures import ThreadPoolExecutor
        self.workers = workers
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="prefetch")
        self.jobs = {}
        self.lock = Lock()

    def refill(self):
        with db() as conn:
            queued = conn.execute("""SELECT id, project, format, sha FROM documents WHERE status='queued' AND format='pdf'
                                     ORDER BY created,id LIMIT ?""", (self.workers * 2,)).fetchall()
        with self.lock:
            wanted = {row["id"] for row in queued}
            for key in [key for key in self.jobs if key[0] not in wanted and self.jobs[key].done()]:
                self.jobs.pop(key)
            running = sum(not job.done() for job in self.jobs.values())
            for row in queued:
                key = (row["id"], row["sha"])
                if key in self.jobs or running >= self.workers:
                    continue
                source = original(row["project"], row["id"], row["format"])
                self.jobs[key] = self.pool.submit(extract_pdf, source, lambda: None)
                running += 1

    def take(self, document, sha):
        with self.lock:
            job = self.jobs.pop((document, sha), None)
        if job is None:
            return None
        try:
            return job.result()
        except Exception:
            return None


PREFETCH = None


def prefetch():
    global PREFETCH
    workers = env_int("INGEST_PREFETCH", 0, low=0, high=8)
    if workers and PREFETCH is None:
        PREFETCH = Prefetch(workers)
    return PREFETCH


def finish_document_cancellation(document):
    with db() as conn:
        current = conn.execute("SELECT status FROM documents WHERE id=?", (document["id"],)).fetchone()
    if not current or current["status"] != "cancelling":
        return
    if document["kind"] in INDEXED_KINDS:
        try:
            clear_vectors(document["project"], document["id"])
        except Exception as failure:
            LOG.warning("Vector cleanup unavailable for cancelled document id=%s type=%s",
                        document["id"], type(failure).__name__)
    with db() as conn:
        conn.execute("UPDATE documents SET status='cancelled',error=NULL WHERE id=? AND status='cancelling'", (document["id"],))


def ingest(doc):
    doc_id, project = doc["id"], doc["project"]
    source = original(project, doc_id, doc["format"])
    bibliography = ""

    def checkpoint():
        with db() as conn:
            ensure_document_running(conn, doc_id)

    if doc["format"] == "pdf":
        checkpoint()
        ahead = prefetch()
        extracted = ahead.take(doc_id, doc.get("sha")) if ahead else None
        if ahead:
            ahead.refill()
        if extracted is None:
            extracted = extract_pdf(source, checkpoint)
        checkpoint()
        metadata, bibliography = enrich(source, doc_id)
        extracted["metadata"].update(metadata)
        if doc["kind"] == "article":
            first_pages = "\n".join(page["text"][:12000] for page in extracted["pages"][:2])
            extracted["metadata"] = open_metadata.complete(extracted["metadata"], first_pages)
    else:
        sections = (docx_sections(source) if doc["format"] == "docx"
                    else [html_text(source)] if doc["format"] == "html" else [source.read_text()])
        extracted = {"pages": [{"number": number, "text": text, "review": False, "printed": None}
                               for number, text in enumerate(sections, 1)],
                     "metadata": {"title": doc["name"], "authors": "", "year": None, "doi": None, "pages": len(sections),
                                  "review_pages": []}}
    checkpoint()
    pages = extracted["pages"]
    extracted["metadata"]["language"] = identify_language("\n".join(page["text"][:3000] for page in pages[:4]))
    rows = []
    indexed = []
    if doc["kind"] in INDEXED_KINDS:
        rows = [(identifier(), doc_id, *chunk) for chunk in chunks(pages)]
        indexed = list(index_texts(rows, extracted["metadata"], pages))
        try:
            clear_vectors(project, doc_id)
            index_vectors(project, doc_id, rows, checkpoint=checkpoint, texts=indexed)
        except DocumentCancelled:
            raise
        except Exception as failure:
            if doc["kind"] != "thesis":
                raise
            LOG.warning("Vector indexing unavailable for thesis id=%s type=%s", doc_id, type(failure).__name__)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_document_running(conn, doc_id)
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
        conn.executemany("INSERT INTO page_features VALUES (?,?,?)", [
            (doc_id, p["number"], dump(p["features"])) for p in pages if p.get("features")
        ])
        conn.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", rows)
        conn.executemany("INSERT INTO lexical VALUES (?,?,?)", [(row[0], project, text) for row, text in zip(rows, indexed)])
        if doc["kind"] in INDEXED_KINDS:
            index_summary(conn, project, doc_id, extracted["metadata"], pages)
        conn.execute("UPDATE documents SET status='ready',metadata=? WHERE id=?",
                     (dump(extracted["metadata"]), doc_id))


def running(conn, run_id):
    return conn.execute("SELECT 1 FROM audits WHERE id=? AND status='running'", (run_id,)).fetchone()


def invalidate_results(conn, run, *, drafts=False, overlaps=False):
    run_id = run["id"]
    # Researcher reviews and feedback stay attached to the results the researcher read.
    conn.execute("""DELETE FROM results WHERE audit=? AND review IS NULL
                    AND NOT EXISTS(SELECT 1 FROM audit_feedback f WHERE f.audit=results.audit AND f.claim_id=results.claim_id)""",
                 (run_id,))
    conn.execute("""DELETE FROM claim_steps WHERE audit=? AND step IN ('chamadas_llm','retry','finalizada')""", (run_id,))
    if drafts:
        conn.execute("UPDATE audit_parts SET drafts=NULL WHERE audit=?", (run_id,))
    if overlaps:
        conn.execute("""UPDATE audit_parts SET payload=json_remove(payload,'$.literal_matches','$.literal_overlap')
                        WHERE audit=?""", (run_id,))
    run["next_part"] = 0


def bind_provider(conn, run):
    run_id = run["id"]
    if not os.environ.get("LLM_BASE_URL", "").strip():
        return False, False
    health = conn.execute("SELECT detail FROM provider_checks WHERE project=? AND fingerprint=? AND status='failed'",
                          (run["project"], provider_check_fingerprint())).fetchone()
    if health:
        raise Paused(health[0])
    identities = {stage: digest(stage_identity(stage)) for stage in ("claims", "judgment")}
    previous = run["scope"].get("inference_stages")
    bound = conn.execute("SELECT fingerprint FROM audit_inference WHERE audit=?", (run_id,)).fetchone()
    full = digest(inference_identity())
    legacy_changed = previous is None and bound is not None and bound[0] != full
    run["scope"]["inference_stages"] = identities
    conn.execute("INSERT OR REPLACE INTO audit_inference VALUES (?,?)", (run_id, full))
    return (legacy_changed or previous is not None and previous["claims"] != identities["claims"],
            legacy_changed or previous is not None and previous["judgment"] != identities["judgment"])


def audit(run):
    run_id = run["id"]
    for field in ("scope", "corpus"):
        run[field] = json.loads(run[field])
    comparing = run["scope"].get("mode") == "analysis"
    deep = run["scope"].get("mode") == "deep"
    uses_model = not deep or bool(run["corpus"])
    expected_version = DEEP_VERSION if deep else COMPARISON_VERSION if comparing else PROMPT_VERSION
    changed_prompt = run["prompt"] != expected_version
    selected = model() if uses_model else ""
    if uses_model and not selected:
        raise Paused("Configure um modelo de linguagem no servidor para executar esta auditoria.")
    # Older runs predate stored scope plans. Reconstruct only once using their original scope rules.
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not running(conn, run_id):
            return
        if uses_model and not conn.execute("SELECT consent FROM projects WHERE id=?", (run["project"],)).fetchone()[0]:
            raise Paused("Autorize o uso do modelo nas configurações do projeto para retomar.")
        extraction_changed, judgment_changed = bind_provider(conn, run) if uses_model else (False, False)
        ids = [doc["id"] for doc in run["corpus"]]
        index = conn.execute("""SELECT d.id,d.sha,d.status,d.metadata,count(c.id),min(c.id),max(c.id)
                                FROM documents d LEFT JOIN chunks c ON c.document=d.id
                                WHERE d.project=? AND d.id IN (SELECT value FROM json_each(?)) GROUP BY d.id ORDER BY d.id""",
                             (run["project"], dump(ids))).fetchall()
        index_identity = digest([list(row) for row in index])
        retrieval_identity = digest([index_identity, *(os.environ.get(key, "") for key in (
            "EMBEDDING_MODEL", "EMBEDDING_MODEL_REVISION", "RERANKER_MODEL", "RERANKER_MODEL_REVISION", "RERANK_TOP",
            "RAG_ARTICLE_SHORTLIST", "ARTICLE_SHORTLIST", "RAG_RERANK_MIN", "RAG_RERANK_MARGIN", "RAG_LEXICAL_MIN", "RAG_LEXICAL_MARGIN", "QDRANT_URL"))])
        scope = run["scope"]
        index_changed = scope.get("source_index", index_identity) != index_identity
        retrieval_changed = scope.get("retrieval_identity", retrieval_identity) != retrieval_identity
        scope.update(source_index=index_identity, retrieval_identity=retrieval_identity)
        run["index_identity"] = retrieval_identity
        if index_changed and not comparing:
            fresh = {row["id"]: row for row in index if row["status"] == "ready"}
            run["corpus"] = [dict(doc, metadata=json.loads(fresh[doc["id"]]["metadata"]))
                             for doc in run["corpus"] if doc["id"] in fresh]
            conn.execute("DELETE FROM audit_bibliography WHERE audit=?", (run_id,))
        if changed_prompt or extraction_changed or judgment_changed or retrieval_changed:
            invalidate_results(conn, run, drafts=changed_prompt or extraction_changed, overlaps=index_changed)
        run.update(model=selected, prompt=expected_version)
        parts = conn.execute("SELECT part,payload,drafts FROM audit_parts WHERE audit=? ORDER BY part", (run_id,)).fetchall()
        if not parts:
            pages = document_pages(conn, run["document"])
            legacy, detected = split_thesis(pages, run["scope"], legacy=True)
            if not legacy:
                raise Paused("Nenhum trecho extraível encontrado no escopo. Confira o capítulo, páginas ou OCR.")
            run["bibliography"] = "\n".join(filter(None, (run["bibliography"], detected))).strip()
            conn.executemany("INSERT INTO audit_parts(audit,part,payload) VALUES (?,?,?)",
                             [(run_id, index, dump(part)) for index, part in enumerate(legacy)])
            conn.execute("UPDATE audits SET bibliography=?,total=? WHERE id=?",
                         (run["bibliography"], len(legacy), run_id))
            parts = conn.execute("SELECT part,payload,drafts FROM audit_parts WHERE audit=? ORDER BY part", (run_id,)).fetchall()
        if not comparing and run["bibliography"]:
            catalog = conn.execute("SELECT entries FROM audit_bibliography WHERE audit=?", (run_id,)).fetchone()
            if catalog:
                run["bibliography_entries"] = json.loads(catalog[0])
            else:
                with institution_scope(run["scope"].get("institution_aliases")):
                    run["bibliography_entries"] = bibliography_catalog(run["bibliography"], run["corpus"])
                conn.execute("INSERT INTO audit_bibliography VALUES (?,?)", (run_id, dump(run["bibliography_entries"])))
        conn.execute("UPDATE audits SET model=?,prompt=?,scope=?,corpus=?,next_part=? WHERE id=?",
                     (selected, expected_version, dump(run["scope"]), dump(run["corpus"]), run["next_part"], run_id))
    if not comparing:
        previous = run["scope"].get("literal_excluded")
        if previous is None or run["scope"].get("literal_index") != run["index_identity"]:
            previous = excluded_sources(run["project"], run["document"], [doc["id"] for doc in run["corpus"]])
            run["scope"].update(literal_excluded=previous, literal_index=run["index_identity"])
            with db() as conn:
                conn.execute("UPDATE audits SET scope=? WHERE id=?", (dump(run["scope"]), run_id))
        excluded = {item["document"] for item in previous}
        run["literal_sources"] = [doc["id"] for doc in run["corpus"] if doc["id"] not in excluded]
    entries = parts[run["next_part"]:]
    def acknowledge(entry):
        with db() as conn:
            conn.execute("""UPDATE audits SET next_part=?,updated=CURRENT_TIMESTAMP
                            WHERE id=? AND status='running'""", (entry["part"] + 1, run_id))
            return running(conn, run_id)

    workers = concurrency()
    if workers == 1 or not uses_model or comparing:
        for entry in entries:
            process_part(run, entry, comparing, deep, uses_model)
            if not acknowledge(entry):
                return
    else:
        with ThreadPoolExecutor(max_workers=workers) as claims, ThreadPoolExecutor(max_workers=min(2, workers)) as planner:
            run["_claim_pool"] = claims
            width = min(2, workers)
            for start in range(0, len(entries), width):
                batch = entries[start:start + width]
                jobs = [planner.submit(process_part, run, entry, comparing, deep, uses_model) for entry in batch]
                for entry, job in zip(batch, jobs):
                    job.result()
                    if not acknowledge(entry):
                        return
    with db() as conn:
        if running(conn, run_id):
            pending = conn.execute("SELECT 1 FROM claim_steps WHERE audit=? AND status='falha_tecnica' LIMIT 1",
                                   (run_id,)).fetchone()
            status = "concluida_com_pendencias" if pending else "completed"
            conn.execute("UPDATE audits SET status=?,updated=CURRENT_TIMESTAMP WHERE id=?", (status, run_id))
            transition(conn, run_id, status)


def process_part(run, entry, comparing, deep, uses_model):
    with institution_scope(run["scope"].get("institution_aliases")):
        return process_scoped_part(run, entry, comparing, deep, uses_model)


def process_scoped_part(run, entry, comparing, deep, uses_model):
    run_id = run["id"]
    index = entry["part"]
    profile = run["scope"].get("profile", "padrao")
    with db() as conn:
        if not running(conn, run_id):
            return
        ready = {row[0] for row in conn.execute("SELECT claim_id FROM results WHERE audit=? AND part=?",
                                               (run_id, index))}
        queued = dict(conn.execute("""SELECT claim_id,not_before FROM claim_steps
                                      WHERE audit=? AND step='retry' AND status='retry_wait'""", (run_id,)))
        conn.execute("UPDATE audit_activity SET stage='extracao_llm' WHERE audit=?", (run_id,))
    saved = ready
    part = json.loads(entry["payload"])
    if not comparing and not part["review"] and "literal_matches" not in part:
        def credits(first, last):
            attribution = citation_attribution(part, first, last, corpus=run["corpus"])
            if not attribution["citation"]:
                return []
            resolved, _ = resolve_sources(attribution["citation"], run.get("bibliography_entries", run["bibliography"]),
                                          run["corpus"], choices=run["scope"].get("citation_choices"))
            return resolved

        matches = all_matches(run["project"], part, run["literal_sources"], credits)
        for match in matches:
            match["location"] = {"document": run["document"], "page": part["page"],
                                 "start": part["start"] + match["start"], "end": part["start"] + match["end"]}
        part["literal_matches"] = matches
        with db() as conn:
            conn.execute("""UPDATE audit_parts SET payload=? WHERE audit=? AND part=?
                            AND EXISTS(SELECT 1 FROM audits WHERE id=? AND status='running')""",
                         (dump(part), run_id, index, run_id))
    if comparing:
        if saved:
            drafts = []
        else:
            with db() as conn:
                drafts = [comparison_finding(run, part, index, source_batches(conn, run["corpus"]))]
    elif deep and not uses_model:
        drafts = [{"claim_id": digest([run["document"], index]), "claim": f"Trecho {index + 1}", "quote": part["text"],
                   **citation_attribution(part, 0, len(part["text"]), corpus=run["corpus"]),
                   "location": {"document": run["document"], "page": part["page"],
                                                "start": part["start"], "end": part["end"]}}]
    elif entry["drafts"] is not None:
        drafts = json.loads(entry["drafts"])
    else:
        part_task = f"part:{index}"
        if queued.get(part_task, 0) > time.time():
            raise RetryLater("A extração aguarda uma nova tentativa.", queued[part_task] - time.time())
        try:
            with collect() as extraction_timings, claim_context(run_id, part_task, profile, project=run["project"]):
                drafts = draft_claims(run, part)
        except RetryLater as failure:
            with db() as conn:
                save_terminal(conn, run_id, part_task, "retry", "retry_wait", str(failure), time.time() + failure.delay)
            raise
        except TechnicalFailure as failure:
            extraction_timings = {}
            claim = {"claim_id": part_task, "claim": f"Trecho {index + 1}", "quote": part["text"], "citation": "",
                     "location": {"document": run["document"], "page": part["page"],
                                  "start": part["start"], "end": part["end"]}}
            drafts = [{**indeterminate(claim, str(failure)), "extraction_status": "falha_tecnica", "technical_stage": "extracao"}]
        with db() as conn:
            conn.execute("DELETE FROM claim_steps WHERE audit=? AND claim_id=? AND step='retry'", (run_id, part_task))
        for draft in drafts:
            draft["timings"] = {name: {**value, "shared": True}
                                for name, value in {**part.get("plan_timings", {}), **extraction_timings}.items()}
        with db() as conn:
            conn.execute("""UPDATE audit_parts SET drafts=? WHERE audit=? AND part=?
                            AND EXISTS(SELECT 1 FROM audits WHERE id=? AND status='running')""",
                         (dump(drafts), run_id, index, run_id))
    if deep and not drafts:
        drafts = [{"claim_id": digest([run["document"], index]), "claim": f"Trecho {index + 1}", "quote": part["text"],
                   "citation": "", "extraction_status": "sem_afirmacao",
                   "location": {"document": run["document"],
                   "page": part["page"], "start": part["start"], "end": part["end"]}}]
    def process_claim(claim):
        claim_id = claim["claim_id"]
        if (run["scope"].get("citation_only") and not comparing and not claim.get("citation")
                and claim.get("extraction_status") != "falha_tecnica") or claim_id in saved:
            return None
        if queued.get(claim_id, 0) > time.time():
            return RetryLater("Uma afirmação aguarda nova tentativa.", queued[claim_id] - time.time())
        with db() as conn:
            if not running(conn, run_id):
                return None
            save_terminal(conn, run_id, claim_id, "extraida", "completed", {"part": index})
            conn.execute("UPDATE audit_activity SET stage='julgamento_llm' WHERE audit=?", (run_id,))
        timings = {}
        started = time.perf_counter()
        try:
            with collect() as timings, claim_context(run_id, claim_id, profile, project=run["project"]), institution_scope(run["scope"].get("institution_aliases")):
                if comparing or claim.get("extraction_status") in {"localizacao_nao_confirmada", "falha_tecnica"}:
                    result = claim
                else:
                    result = analyze_claim(run, claim) if deep else audit_claim(run, claim)
        except RetryLater as failure:
            with db() as conn:
                save_terminal(conn, run_id, claim_id, "retry", "retry_wait",
                              {"reason": str(failure), "delay": failure.delay}, time.time() + failure.delay)
            return failure
        except TechnicalFailure as failure:
            result = {**indeterminate(claim, str(failure)), "technical_stage": "julgamento"}
        failed = (result.get("extraction_status") in {"falha_tecnica", "localizacao_nao_confirmada"}
                  or result.get("technical_stage") or result.get("reason_code") == "avaliacao_invalida")
        with db() as conn:
            previous = conn.execute("SELECT payload FROM claim_steps WHERE audit=? AND claim_id=? AND step='retry'",
                                    (run_id, claim_id)).fetchone()
            if previous:
                retry = json.loads(previous[0])
                if isinstance(retry, dict):
                    timings["espera_retry"] = {"s": retry["delay"], "n": 1}
                conn.execute("UPDATE claim_steps SET status='recuperada' WHERE audit=? AND claim_id=? AND step='retry'",
                             (run_id, claim_id))
            result = {**result, "timings": {**claim.get("timings", {}), **timings},
                      "processing_seconds": time.perf_counter() - started}
            if failed:
                result["processing_status"] = "falha_tecnica"
            inserted = conn.execute("""INSERT OR IGNORE INTO results(audit,claim_id,part,payload)
                            SELECT ?,?,?,? WHERE EXISTS(SELECT 1 FROM audits WHERE id=? AND status='running')""",
                         (run_id, claim_id, index, dump(result), run_id)).rowcount
            if inserted:
                save_terminal(conn, run_id, claim_id, "finalizada", "falha_tecnica" if failed else "completed",
                              {"part": index, "reason": result.get("rationale") if failed else None})
        return None

    if len(drafts) > 1 and (executor := run.get("_claim_pool")):
        futures = [executor.submit(process_claim, claim) for claim in drafts]
        try:
            delays = [failure for future in as_completed(futures) if (failure := future.result())]
        except Paused:
            for future in futures:
                future.cancel()
            raise
    else:
        delays = [failure for claim in drafts if (failure := process_claim(claim))]
    if delays:
        raise min(delays, key=lambda failure: failure.delay)


def release_waiting():
    with db() as conn:
        now = time.time()
        waiting = conn.execute("SELECT id,status FROM audits WHERE status IN ('retry_wait','aguardando_provedor')").fetchall()
        for run in waiting:
            if run["status"] == "retry_wait":
                due = conn.execute("""SELECT min(not_before) FROM claim_steps WHERE audit=? AND step='retry'
                                      AND status='retry_wait'""", (run["id"],)).fetchone()[0]
                if due and due > now:
                    continue
                conn.execute("UPDATE audits SET status='queued' WHERE id=?", (run["id"],))
                transition(conn, run["id"], "queued")


def probe_provider():
    try:
        fingerprint = provider_check_fingerprint()
    except Paused:
        return
    breaker = provider_recovery.blocked(fingerprint)
    with db() as conn:
        waiting = conn.execute("SELECT id,project FROM audits WHERE status='aguardando_provedor' ORDER BY created").fetchall()
    if not waiting:
        return
    now = time.time()
    if breaker and now - breaker["opened"] >= provider_recovery.PROBE_LIMIT:
        with db() as conn:
            for run in waiting:
                conn.execute("UPDATE audits SET status='paused',error=? WHERE id=? AND status='aguardando_provedor'",
                             (breaker["detail"], run["id"]))
                transition(conn, run["id"], "paused")
        return
    if breaker and breaker["probe_at"] > now:
        return
    try:
        check_provider(waiting[0]["project"])
    except Paused as failure:
        provider_recovery.failure(fingerprint, str(failure), permanent=bool(breaker and breaker["permanent"]))
        with db() as conn:
            conn.execute("""UPDATE provider_breakers SET opened=coalesce(opened,?),probe_at=? WHERE fingerprint=?""",
                         (now, now + provider_recovery.PROBE_INTERVAL, fingerprint))
        return
    provider_recovery.clear(fingerprint)
    with db() as conn:
        conn.executemany("""UPDATE provider_checks SET status='ok',detail='O provedor voltou a responder.'
                            WHERE project=? AND fingerprint=?""", [(run["project"], fingerprint) for run in waiting])
        for run in waiting:
            updated = conn.execute("UPDATE audits SET status='queued' WHERE id=? AND status='aguardando_provedor'",
                                   (run["id"],)).rowcount
            if updated:
                transition(conn, run["id"], "queued")


def heartbeat(table, job, stop):
    while not stop.is_set():
        with db() as conn:
            conn.execute("INSERT OR REPLACE INTO job_heartbeats VALUES (?,?,?)", (table, job, time.time()))
        stop.wait(15)


def process_once(lane=None):
    if lane not in {"ingest", "chat"}:
        release_waiting()
        probe_provider()
    jobs = (("audit", "audits", audit), ("chat", "chat_jobs", process_chat_job), ("ingest", "documents", ingest))
    for owner, table, handler in jobs:
        if lane is not None and owner != lane:
            continue
        record = take(table)
        if not record:
            continue
        token = JOB.set((record["id"], table))
        stop = Event()
        pulse = Thread(target=heartbeat, args=(table, record["id"], stop), daemon=True)
        pulse.start()
        try:
            if table == "documents" and record["kind"] == "chat":
                with chat_source_lock():
                    with db() as conn:
                        exists = conn.execute("SELECT 1 FROM documents WHERE id=?", (record["id"],)).fetchone()
                    if exists:
                        handler(record)
            else:
                handler(record)
        except DocumentCancelled:
            pass
        except RocmPdfFailure as failure:
            with db() as conn:
                conn.execute("UPDATE documents SET status='failed',error=? WHERE id=? AND status='running'",
                             (str(failure), record["id"]))
        except Paused as reason:
            LOG.warning("Job paused table=%s id=%s code=%s reason=%s", table, record["id"],
                        getattr(reason, "code", None), reason)
            with db() as conn:
                if table == "audits":
                    # Configuration errors park immediately; only the health probe can resume them.
                    status = ("aguardando_provedor" if isinstance(reason, ProviderWaiting) else
                              "retry_wait" if isinstance(reason, RetryLater) else "paused")
                    updated = conn.execute("""UPDATE audits SET status=?,error=?,error_code=?
                                              WHERE id=? AND status='running'""",
                                           (status, str(reason), getattr(reason, "code", None), record["id"])).rowcount
                    if updated:
                        transition(conn, record["id"], status)
                else:
                    conn.execute(f"UPDATE {table} SET status='paused',error=? WHERE id=? AND status='running'",
                                 (str(reason), record["id"]))
        except Exception as failure:
            LOG.error("Job failure table=%s id=%s type=%s", table, record["id"], type(failure).__name__, exc_info=True)
            message = ("Não foi possível extrair ou indexar o documento." if table == "documents"
                       else "Falha de processamento. Retome após verificar a configuração.")
            with db() as conn:
                changed = conn.execute(f"UPDATE {table} SET status='failed',error=? WHERE id=? AND status='running'",
                                       (message, record["id"])).rowcount
                if changed and table == "audits":
                    transition(conn, record["id"], "failed")
        finally:
            stop.set()
            pulse.join()
            with db() as conn:
                conn.execute("DELETE FROM job_heartbeats WHERE lane=? AND job=?", (table, record["id"]))
            if table == "documents":
                finish_document_cancellation(record)
            JOB.reset(token)
        return True
    return False


def recover(lane, *, restart=False):
    # Each lane has an exclusive lock. A new owner can immediately take interrupted jobs.
    tables = ("documents",) if lane == "ingest" else ("audits", "chat_jobs") if lane == "audit" else ("documents", "audits", "chat_jobs")
    with db() as conn:
        cutoff = time.time() - 120
        for table in tables:
            stale = conn.execute(f"""SELECT t.id FROM {table} t LEFT JOIN job_heartbeats h
                                    ON h.lane=? AND h.job=t.id WHERE t.status='running' AND (? OR h.seen < ?)""",
                                 (table, int(restart), cutoff)).fetchall()
            for row in stale:
                job = row[0]
                if table == "audits":
                    conn.execute("""UPDATE usage SET status='unknown' WHERE run=? AND status='pending'""", (job,))
                    state = conn.execute("SELECT since FROM audit_activity WHERE audit=? AND status='running'", (job,)).fetchone()
                    beat = conn.execute("SELECT seen FROM job_heartbeats WHERE lane='audits' AND job=?", (job,)).fetchone()
                    if state and beat:
                        conn.execute("UPDATE audit_activity SET since=since+? WHERE audit=?",
                                     (max(0, time.time() - max(beat[0], state[0])), job))
                    transition(conn, job, "queued")
                conn.execute(f"UPDATE {table} SET status='queued' WHERE id=? AND status='running'", (job,))
                conn.execute("DELETE FROM job_heartbeats WHERE lane=? AND job=?", (table, job))
        conn.execute("""UPDATE usage SET status='unknown' WHERE status='pending'
                        AND created < datetime('now','-15 minutes')
                        AND NOT EXISTS(SELECT 1 FROM job_heartbeats WHERE job=usage.run AND seen>?)""", (cutoff,))
        conn.execute("""UPDATE usage SET status='released' WHERE status='unknown' AND created < datetime('now',?)
                        AND NOT EXISTS(SELECT 1 FROM job_heartbeats WHERE job=usage.run AND seen>?)""",
                     (f"-{env_release_hours()} hours", cutoff))
        cancelled = conn.execute("SELECT * FROM documents WHERE status='cancelling'").fetchall() if "documents" in tables else []
    for document in cancelled:
        finish_document_cancellation(document)


def env_release_hours():
    return env_int("LLM_UNKNOWN_RESERVATION_HOURS", 72, low=1, high=8760)


def chat_loop(stop):
    """A FIFO consumer that shares the audit worker's model queues and provider limits.

    A long audit can occupy the main loop for hours. Never take a second audit here.
    CHAT_WORKERS consumers answer different conversations at once; take() keeps each conversation in order.
    """
    while not stop.is_set():
        try:
            with db() as conn:
                pending = conn.execute("SELECT 1 FROM chat_jobs WHERE status='queued' LIMIT 1").fetchone()
            if pending and process_once("chat"):
                continue
        except Exception:
            LOG.exception("Falha ao consultar a fila do chat")
            stop.wait(1)
        stop.wait(.25)


def companion_lane():
    """The ingestion lane inside the analysis process. If it stops, the whole process does, and the service restarts."""
    try:
        work_loop("ingest", "worker.lock")
    except BaseException:
        LOG.exception("A fila de importação parou")
    finally:
        os._exit(1)


def work_loop(lane, lock_name, warm=None, companion=False):
    setup_logging()
    if lane == "ingest":
        os.nice(5)
    with (Path(DATA) / lock_name).open("a") as lock:
        filelock.lock(lock, blocking=False)
        recover(lane, restart=True)
        if lane == "audit":
            from .retrieval import prewarm
            try:
                loading = prewarm()
                if loading is not None and warm is not None:
                    loading.join()  # the other lane loads its copy only after this one is in memory
            finally:
                if warm is not None:
                    warm.set()
            if companion:
                Thread(target=companion_lane, name="ingest", daemon=True).start()
        elif warm is not None:
            # Loading the GPU models peaks at several GB per process; two lanes loading at once exceed the container limit.
            warm.wait(300)
        stop = Event()
        chats = []
        if lane == "audit":
            chats = [Thread(target=chat_loop, args=(stop,), name=f"chat-{number}", daemon=True)
                     for number in range(env_int("CHAT_WORKERS", 3, high=8))]
            for chat in chats:
                chat.start()
        try:
            last = 0
            while True:
                if time.monotonic() - last >= 30:
                    recover(lane)
                    last = time.monotonic()
                if not process_once(lane):
                    time.sleep(1)
        finally:
            stop.set()
            for chat in chats:
                chat.join()


def main():
    import argparse
    import multiprocessing
    import signal

    parser = argparse.ArgumentParser(description="Worker de análise e ingestão.")
    parser.add_argument("--lane", choices=("audit", "ingest"))
    args = parser.parse_args()
    initialize()
    if args.lane:
        work_loop(args.lane, "worker.lock" if args.lane == "ingest" else "audit-worker.lock")
        return
    # Keep the original single-service entry point. Each lane owns its lock and its model instances.
    context = multiprocessing.get_context("spawn")
    warm = context.Event()
    if os.environ.get("WORKER_SHARED_MODELS") == "1":
        # One copy of the models for both lanes. On MIGraphX the analysis process keeps about 14 GB and a second
        # embedding model peaks at 8 GB while loading: every upload after a start went over the 20 GB limit.
        children = [context.Process(target=work_loop, args=("audit", "audit-worker.lock", None, True), name="audit")]
    else:
        children = [context.Process(target=work_loop, args=(lane, lock, warm), name=lane) for lane, lock in
                    (("audit", "audit-worker.lock"), ("ingest", "worker.lock"))]
    def stop(_signal, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    for child in children:
        child.start()
    try:
        while all(child.is_alive() for child in children):
            time.sleep(1)
        raise SystemExit(1)
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
        for child in children:
            child.join()



if __name__ == "__main__":
    setup_logging()
    main()

import asyncio
from collections import Counter
import csv
import fcntl
import hashlib
import hmac
import io
import json
import logging
import os
import re
import shutil
import sqlite3
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .audit import CLASSES, metrics, split_thesis
from .audit_export import render_annotated_pdf, render_report
from .citations import (DEFAULT_INHERITANCE_PARAGRAPHS, DOI, NUMBERED, bibliography_catalog, numbered_entries, bibliography_coverage,
                        citation_key, citation_preview, institution_scope, normalized_words)
from .chat_answers import answer_chat, record_chat
from .chat_sources import clean_chat_archives
from .comparison import VERSION as COMPARISON_VERSION, comparison_summary, passages, source_batches
from .confidence import estimate_confidence, extraction_confidence
from .crossref import CrossrefUnavailable, lookup as lookup_crossref
from .db import CHAT_RETENTION, create_chat_session, db, document_pages, dump, identifier, initialize, original
from .deep_analysis import VERSION as DEEP_VERSION
from .library import CHAT_KNOWLEDGE_KIND_SQL, SOURCE_KINDS, SOURCE_KIND_SQL
from .execution import audit_progress, transition
from .telemetry import collect
from .evidence import quote_span
from .language import identify_language
from .llm import PROMPT_VERSION, Paused, check_provider, digest, inference_identity, model, provider_check_fingerprint, settings, stage_identity
from .messages import EXTRACTION_MESSAGES
from .pdf_highlight import pdf_rectangles
from .pilot import estimate_run, evaluate as evaluate_pilot
from .retrieval import index_summary, clear_vectors
from .revision import MAX_CHARACTERS as MAX_REVISION_CHARACTERS, compare as compare_revisions
from .style_analysis import inspect_pages

MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "25")) * 1024 * 1024
MAX_FILES = 100
MAX_LIBRARY_PDFS = 200
PDF_BATCH_BUSY = "Aguarde a conclusão do lote de PDFs deste projeto para enviar outro."
UPLOAD_BATCH_SECONDS = 1800
CHAT_SESSION_HEADER = "X-Thesys-Chat-Session"
CONFIRM_TOKEN_HEADER = "X-Thesys-Confirm-Token"
CHAT_PURGE_INTERVAL = 60
TRIMMED = Annotated[str, StringConstraints(strip_whitespace=True)]
ChatSessionHeader = Annotated[str | None, Header(alias=CHAT_SESSION_HEADER, max_length=64)]
LOG = logging.getLogger(__name__)


async def purge_chat_archives():
    while True:
        await asyncio.sleep(CHAT_PURGE_INTERVAL)
        try:
            await run_in_threadpool(clean_chat_archives)
        except sqlite3.Error:
            LOG.exception("Falha ao expurgar conversas arquivadas")


@asynccontextmanager
async def lifespan(_):
    initialize()
    from .retrieval import prewarm
    prewarm()
    await run_in_threadpool(clean_chat_archives)
    cleanup = asyncio.create_task(purge_chat_archives())
    try:
        yield
    finally:
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup


app = FastAPI(title="Thesys", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
bearer = HTTPBearer(auto_error=False)


@app.middleware("http")
async def private_api(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def auth(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    try:
        tokens = json.loads(os.environ.get("THESYS_USERS", "{}"))
    except json.JSONDecodeError:
        tokens = None
    if not isinstance(tokens, dict):
        raise HTTPException(503, "A configuração de acesso está inválida. Revise THESYS_USERS no servidor.")
    if credentials:
        for user, token in tokens.items():
            if isinstance(token, str) and len(token) >= 24 and not token.startswith("SUBSTITUA_") and hmac.compare_digest(
                token.encode(), credentials.credentials.encode()
            ):
                return user
    raise HTTPException(401, "Token de acesso inválido.", headers={"WWW-Authenticate": "Bearer"})


User = Annotated[str, Depends(auth)]


def project_for(conn, project, user):
    row = conn.execute("SELECT * FROM projects WHERE id=? AND owner=?", (project, user)).fetchone()
    if not row:
        raise HTTPException(404, "Projeto não encontrado.")
    return dict(row)


def document_for(conn, document, user):
    row = conn.execute("""SELECT d.* FROM documents d JOIN projects p ON p.id=d.project
                          WHERE d.id=? AND p.owner=? AND (d.chat_session IS NULL OR EXISTS
                            (SELECT 1 FROM chat_sessions s WHERE s.id=d.chat_session AND
                             (s.archived_at IS NULL OR s.archived_at > datetime('now', ?))))""",
                       (document, user, CHAT_RETENTION)).fetchone()
    if not row:
        raise HTTPException(404, "Documento não encontrado.")
    return dict(row)


def audit_for(conn, audit, user):
    row = conn.execute("""SELECT a.* FROM audits a JOIN projects p ON p.id=a.project
                          WHERE a.id=? AND p.owner=?""", (audit, user)).fetchone()
    if not row:
        raise HTTPException(404, "Auditoria não encontrada.")
    return dict(row)


class Project(BaseModel):
    name: TRIMMED = Field(min_length=1, max_length=100)


class Consent(BaseModel):
    consent: bool


class AuditableText(BaseModel):
    name: TRIMMED = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=300_000)

    @field_validator("text")
    @classmethod
    def nonempty_text(cls, text):
        if not text.strip():
            raise ValueError("Digite o texto da tese.")
        return text


class ChatSourceText(AuditableText):
    text: str = Field(min_length=1, max_length=30000)


class Metadata(BaseModel):
    title: TRIMMED = Field(min_length=1, max_length=350)
    authors: str = Field(default="", max_length=350)
    year: int | None = Field(default=None, ge=1000, le=2200)
    doi: str | None = Field(default=None, pattern=r"^10\.\d{4,9}/\S+$", max_length=200)
    url: str | None = Field(default=None, max_length=2000)
    own_work: bool = False

    @model_validator(mode="after")
    def public_url(self):
        if self.url:
            parsed = urlsplit(self.url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("Informe uma URL HTTP ou HTTPS sem credenciais.")
        return self


class Scope(BaseModel):
    document: str
    first: int = Field(default=1, ge=1, le=1500)
    last: int = Field(default=1500, ge=1, le=1500)
    paragraph_first: int = Field(default=1, ge=1)
    paragraph_last: int = Field(default=50000, ge=1)
    chapter: TRIMMED = Field(default="", max_length=120)
    bibliography: str = Field(default="", max_length=280_000)
    context: str = Field(default="", max_length=800)
    profile: Literal["rapido", "padrao", "rigoroso"] = "padrao"
    citation_only: bool = False
    citation_inheritance_paragraphs: int = Field(default=DEFAULT_INHERITANCE_PARAGRAPHS, ge=0, le=50)

    @model_validator(mode="after")
    def ordered(self):
        if self.first > self.last or self.paragraph_first > self.paragraph_last:
            raise ValueError("Informe um intervalo em ordem crescente.")
        return self


class ChatRequest(BaseModel):
    model_config = {"extra": "forbid"}

    question: TRIMMED = Field(min_length=1, max_length=3000)
    language: str = Field(default="português", min_length=2, max_length=40)


class ComparisonRequest(BaseModel):
    document: TRIMMED = Field(min_length=1, max_length=100)
    sources: list[TRIMMED] | None = Field(default=None, min_length=1, max_length=MAX_FILES)
    bibliography: str = Field(default="", max_length=280_000)
    profile_confirmed: bool = False
    material_kind: Literal["thesis", "article", "other"] | None = None
    language: Literal["pt", "en"] | None = None
    section_id: str | None = Field(default=None, min_length=1, max_length=100)
    profile: Literal["rapido", "padrao", "rigoroso"] = "padrao"
    citation_only: bool = False
    citation_inheritance_paragraphs: int = Field(default=DEFAULT_INHERITANCE_PARAGRAPHS, ge=0, le=50)

    @model_validator(mode="after")
    def distinct(self):
        if self.sources and (self.document in self.sources or len(set(self.sources)) != len(self.sources)):
            raise ValueError("Selecione fontes distintas do material analisado.")
        if self.sources and self.section_id:
            raise ValueError("As seções usam os artigos da biblioteca do projeto.")
        return self


class BibliographyInput(BaseModel):
    bibliography: TRIMMED = Field(min_length=1, max_length=280_000)


class InstitutionSettings(BaseModel):
    aliases: dict[str, list[str]] = Field(max_length=100)

    @model_validator(mode="after")
    def validate_aliases(self):
        for abbreviation, names in self.aliases.items():
            if not abbreviation.isascii() or not abbreviation.isalnum() or not 2 <= len(abbreviation) <= 30:
                raise ValueError("Use siglas de 2 a 30 letras ou números sem espaços.")
            if not 1 <= len(names) <= 20 or any(not name.strip() or len(name) > 180 for name in names):
                raise ValueError("Informe de 1 a 20 nomes por instituição, com até 180 caracteres cada.")
        return self


class CitationChoice(BaseModel):
    citation: TRIMMED = Field(min_length=1, max_length=200)
    article: TRIMMED = Field(min_length=1, max_length=100)


class ThesisSection(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    title: TRIMMED = Field(min_length=1, max_length=120)
    pages: str = Field(min_length=1, max_length=800)


class ThesisSections(BaseModel):
    sections: list[ThesisSection] = Field(max_length=100)


class UploadBatchRequest(BaseModel):
    files: int = Field(ge=1, le=MAX_LIBRARY_PDFS)


class StyleRequest(BaseModel):
    document: str | None = Field(default=None, min_length=1, max_length=100)
    text: str | None = Field(default=None, min_length=1, max_length=60_000)
    first: int = Field(default=1, ge=1, le=1500)
    last: int | None = Field(default=None, ge=1, le=1500)
    profile_confirmed: bool = False

    @model_validator(mode="after")
    def valid_source(self):
        if (self.document is None) == (self.text is None) or (self.text is not None and not self.text.strip()):
            raise ValueError("Selecione um documento ou informe um trecho em texto.")
        if not self.first <= (self.last or self.first) <= self.first + 9:
            raise ValueError("Selecione até 10 páginas consecutivas em ordem crescente.")
        if not self.document and (self.first != 1 or self.last is not None):
            raise ValueError("Intervalos de páginas exigem um documento.")
        return self


class ReviewEvidence(BaseModel):
    document: str
    page: int = Field(ge=1, le=1500)
    quote: TRIMMED = Field(min_length=15, max_length=1800)


class Review(BaseModel):
    verdict: Literal["sustentada", "parcial", "contraditória", "não sustentada", "fora do escopo da fonte", "fonte não disponível", "sem referência", "indeterminada"]
    note: TRIMMED = Field(min_length=1, max_length=1000)
    evidence: ReviewEvidence | None = None
    false_positive: bool = False


class VerdictFeedback(BaseModel):
    agree: bool
    source_present: bool | None = None


class PilotRecord(BaseModel):
    manual_seconds: int = Field(gt=0, le=604800)
    tool_seconds: int = Field(gt=0, le=604800)
    citations_present: int = Field(ge=0, le=10000)
    citations_correct: int = Field(ge=0, le=10000)
    budget_usd: float = Field(ge=0, le=10000, allow_inf_nan=False)
    reuse: bool
    rating: int = Field(ge=0, le=10)

    @model_validator(mode="after")
    def consistent(self):
        if self.citations_correct > self.citations_present:
            raise ValueError("Informe até o total de citações com PDF disponível.")
        return self


class RevisionRange(BaseModel):
    document: str = Field(min_length=1, max_length=100)
    first: int = Field(default=1, ge=1, le=1500)
    last: int | None = Field(default=None, ge=1, le=1500)

    @model_validator(mode="after")
    def ordered(self):
        if self.last is not None and self.first > self.last:
            raise ValueError("A página inicial deve preceder a página final.")
        return self


class RevisionComparison(BaseModel):
    before: RevisionRange
    after: RevisionRange


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/projects")
def projects(user: User):
    with db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM projects WHERE owner=? ORDER BY created DESC", (user,))]


@app.post("/projects", status_code=201)
def create_project(request: Project, user: User):
    project = identifier()
    with db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name) VALUES (?,?,?)", (project, user, request.name.strip()))
        create_chat_session(conn, project)
        return project_for(conn, project, user)


@app.patch("/projects/{project}")
def consent(project: str, request: Consent, user: User):
    with db() as conn:
        project_for(conn, project, user)
        conn.execute("UPDATE projects SET consent=? WHERE id=?", (request.consent, project))
        return project_for(conn, project, user)


@app.delete("/projects/{project}", status_code=204)
def delete_project(project: str, user: User, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
                   confirmation: Annotated[str | None, Header(alias=CONFIRM_TOKEN_HEADER)] = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        if not credentials or not confirmation or not hmac.compare_digest(confirmation.encode(), credentials.credentials.encode()):
            raise HTTPException(403, "Confirme a exclusão com o mesmo token de acesso usado para entrar no Thesys.")
        if any(conn.execute(f"SELECT 1 FROM {table} WHERE project=? AND status IN ('running','cancelling')", (project,)).fetchone()
               for table in ("documents", "audits", "chat_jobs")):
            raise HTTPException(409, "Aguarde a tarefa em execução antes de excluir o projeto.")
        clear_vectors(project)
        folder = original(project, "", "pdf").parent
        if folder.exists():
            shutil.rmtree(folder)
        conn.execute("""UPDATE retired_spend SET cost=cost+(
                       SELECT coalesce(sum(CASE WHEN status IN ('pending','unknown') THEN reserved ELSE cost END),0)
                       FROM usage WHERE project=?) WHERE singleton=1""", (project,))
        conn.execute("DELETE FROM lexical WHERE project=?", (project,))
        conn.execute("DELETE FROM article_summaries WHERE project=?", (project,))
        conn.execute("DELETE FROM projects WHERE id=?", (project,))
    return Response(status_code=204)


def doc_json(row):
    data = dict(row)
    data.pop("chat_consumed", None)
    data.pop("chat_removed", None)
    data["metadata"] = json.loads(row["metadata"])
    return data


@app.get("/projects/{project}/documents")
def documents(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return [doc_json(row) for row in conn.execute(
            "SELECT * FROM documents WHERE project=? AND chat_session IS NULL ORDER BY created DESC,rowid DESC", (project,)
        )]


def save(conn, project, kind, format, name, content, *, session=None):
    sha = hashlib.sha256(content).hexdigest()
    if session is not None:
        sha = digest([session, sha])
        existing = conn.execute("SELECT * FROM documents WHERE project=? AND kind='chat' AND sha=?",
                                (project, sha)).fetchone()
    elif format == "pdf":
        # Reference articles and materials under analysis are separate: a thesis sent for analysis never turns
        # into (or is answered with) a library article, and only articles form the knowledge base.
        kinds = SOURCE_KINDS if kind in SOURCE_KINDS else ["thesis", "analysis"]
        existing = conn.execute("""SELECT * FROM documents WHERE project=? AND chat_session IS NULL AND format='pdf' AND sha=?
                                   AND kind IN (SELECT value FROM json_each(?))
                                   ORDER BY (kind=?) DESC, rowid LIMIT 1""", (project, sha, dump(kinds), kind)).fetchone()
    else:
        existing = conn.execute("SELECT * FROM documents WHERE project=? AND kind=? AND sha=?",
                                (project, kind, sha)).fetchone()
    if existing:
        if session is not None and existing["chat_removed"]:
            conn.execute("UPDATE documents SET chat_removed=0 WHERE id=?", (existing["id"],))
            if existing["status"] not in {"cancelled", "failed"}:
                return doc_json(existing)
        if existing["kind"] == kind and existing["status"] in {"cancelled", "failed"}:
            # A cancelled or failed import is not in the library: sending the file again restarts it.
            path = original(project, existing["id"], format)
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                path.write_bytes(content)
                path.chmod(0o600)
            conn.execute("UPDATE documents SET status='queued',error=NULL,name=? WHERE id=?", (name, existing["id"]))
            return doc_json(conn.execute("SELECT * FROM documents WHERE id=?", (existing["id"],)).fetchone())
        return {**doc_json(existing), "duplicate": True}
    doc = identifier()
    destination = original(project, doc, format)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stream = destination.open("xb")
    try:
        with stream:
            stream.write(content)
        destination.chmod(0o600)
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,chat_session) VALUES (?,?,?,?,?,?,?)",
                     (doc, project, kind, format, name, sha, session))
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return doc_json(conn.execute("SELECT * FROM documents WHERE id=?", (doc,)).fetchone())


@app.post("/projects/{project}/documents", status_code=202)
async def upload(project: str, user: User, request: Request):
    await run_in_threadpool(check_project, project, user)
    return await receive_documents(project, user, request)


async def receive_documents(project, user, request, session=None, *, analysis=False):
    max_files = MAX_FILES if session or analysis else MAX_LIBRARY_PDFS
    # Larger library batches can use multiple requests without raising the per-request byte limit.
    limit = MAX_FILES * MAX_UPLOAD + 1024 * 1024
    too_large = "O lote excede o limite de upload."
    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and int(content_length) > limit:
        raise HTTPException(413, too_large)
    invalid = (f"Envie de 1 a {max_files} PDFs ou DOCX." if session or analysis else
               f"Envie de 1 a {max_files} PDFs e selecione um tipo de documento válido.")
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(422, invalid)
    batch = request.headers.get("X-Thesys-Upload-Batch")
    part = request.headers.get("Idempotency-Key")
    if batch and (not part or len(part) > 100):
        raise HTTPException(422, "Informe a chave da parte do lote.")

    async def limited_body():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit:
                raise HTTPException(413, too_large)
            yield chunk

    with pdf_upload_lock(project):
        await run_in_threadpool(check_pdf_queue, project, user, batch)
        parser = MultiPartParser(request.headers, limited_body(), max_files=max_files, max_fields=1, max_part_size=1024)
        try:
            form = await parser.parse()
        except MultiPartException:
            raise HTTPException(400, invalid) from None
        try:
            files = form.getlist("files")
            kind = form.get("kind", "article")
            if kind not in (*SOURCE_KINDS, "thesis") or not files or not all(isinstance(file, UploadFile) for file in files):
                raise HTTPException(422, invalid)
            kind = "analysis" if analysis else kind
            if batch:
                docs = await run_in_threadpool(save_upload_part, project, user, files, kind, session, batch, part, max_files)
            else:
                docs = await run_in_threadpool(save_uploads, project, user, files, kind, session)
            return {"documents": docs}
        finally:
            await form.close()


def check_project(project, user):
    with db() as conn:
        project_for(conn, project, user)


@contextmanager
def pdf_upload_lock(project):
    # Keep the lock inode outside the project folder, including if the project is deleted.
    folder = original(project, "", "pdf").parents[1] / ".upload-locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (folder / (project + ".lock")).open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(409, PDF_BATCH_BUSY) from None
        yield


def check_pdf_queue(project, user, batch=None):
    with db() as conn:
        project_for(conn, project, user)
        active = conn.execute("SELECT id FROM upload_batches WHERE project=? AND expires>unixepoch()", (project,)).fetchone()
        if active:
            if active["id"] == batch:
                return
            raise HTTPException(409, PDF_BATCH_BUSY)
        if batch:
            raise HTTPException(409, "O lote de envio expirou. Selecione os arquivos novamente.")
        if conn.execute("""SELECT 1 FROM documents WHERE project=? AND format='pdf'
                           AND status IN ('queued','running','cancelling') LIMIT 1""", (project,)).fetchone():
            raise HTTPException(409, PDF_BATCH_BUSY)


@app.post("/projects/{project}/upload-batches", status_code=201)
def start_upload_batch(project: str, user: User, request: UploadBatchRequest):
    check_project(project, user)
    with pdf_upload_lock(project):
        check_pdf_queue(project, user)
        with db() as conn:
            project_for(conn, project, user)
            conn.execute("DELETE FROM upload_batches WHERE expires<=unixepoch()")
            batch = identifier()
            conn.execute("INSERT INTO upload_batches(project,id,expected,expires) VALUES (?,?,?,unixepoch()+?)",
                         (project, batch, request.files, UPLOAD_BATCH_SECONDS))
    return {"id": batch}


@app.delete("/projects/{project}/upload-batches/{batch}", status_code=204)
def finish_upload_batch(project: str, batch: str, user: User):
    check_project(project, user)
    with pdf_upload_lock(project), db() as conn:
        project_for(conn, project, user)
        conn.execute("DELETE FROM upload_batches WHERE project=? AND id=?", (project, batch))
    return Response(status_code=204)


def save_upload_part(project, user, files, kind, session, batch, part, max_files):
    fingerprint = digest([kind, session, [(item.filename, item.size) for item in files]])
    with db() as conn:
        prior = conn.execute("SELECT fingerprint,result FROM upload_batch_parts WHERE batch=? AND key=?", (batch, part)).fetchone()
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise HTTPException(409, "A chave desta parte já foi utilizada com outro envio.")
            return json.loads(prior["result"])
        row = conn.execute("SELECT expected,received FROM upload_batches WHERE id=? AND project=?", (batch, project)).fetchone()
        if not row or row["received"] + len(files) > row["expected"]:
            raise HTTPException(422, "O envio ultrapassa a quantidade de arquivos declarada para o lote.")
        if row["received"] + len(files) > max_files:
            raise HTTPException(422, f"Envie até {max_files} arquivos para este destino.")
    result = save_uploads(project, user, files, kind, session)
    with db() as conn:
        conn.execute("""UPDATE upload_batches SET received=received+?, expires=unixepoch()+?
                        WHERE project=? AND id=?""", (len(files), UPLOAD_BATCH_SECONDS, project, batch))
        conn.execute("INSERT INTO upload_batch_parts VALUES (?,?,?,?)", (batch, part, fingerprint, dump(result)))
    return result


def save_uploads(project, user, files, kind, session=None):
    results = []
    for uploaded in files:
        name = Path(uploaded.filename or "documento.pdf").name[:180]
        content = uploaded.file.read(MAX_UPLOAD + 1)
        word = bool((session or kind == "analysis") and name.casefold().endswith(".docx"))
        web = kind == "pagina_web" and not session and name.casefold().endswith((".html", ".htm"))
        signature = b"PK\x03\x04" if word else b"%PDF-"
        if not content or len(content) > MAX_UPLOAD or (not web and not content.startswith(signature)):
            results.append({"name": name, "error": "Arquivo acima do limite ou com formato inválido."})
            continue
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project_for(conn, project, user)
            if session:
                active_chat(conn, project, session)
            results.append(save(conn, project, "chat" if session else kind, "html" if web else "docx" if word else "pdf",
                                name, content, session=session))
    return results


@app.post("/projects/{project}/text", status_code=202)
def add_text(project: str, request: AuditableText, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        return save(conn, project, "thesis", "txt", request.name, request.text.encode())


@app.post("/projects/{project}/analysis/documents", status_code=202)
async def upload_analysis_documents(project: str, user: User, request: Request):
    await run_in_threadpool(check_project, project, user)
    return await receive_documents(project, user, request, analysis=True)


@app.post("/projects/{project}/analysis/text", status_code=202)
def add_analysis_text(project: str, request: AuditableText, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        return save(conn, project, "analysis", "txt", request.name, request.text.encode())


def section_document(conn, project, document, user):
    item = document_for(conn, document, user)
    if item["project"] != project or item["chat_session"] is not None or item["format"] != "pdf" or item["status"] != "ready":
        raise HTTPException(422, "Selecione um PDF do projeto com extração concluída.")
    return conn.execute("SELECT count(*) FROM pages WHERE document=?", (document,)).fetchone()[0]


def saved_sections(conn, document):
    row = conn.execute("SELECT sections FROM thesis_sections WHERE document=?", (document,)).fetchone()
    return json.loads(row["sections"]) if row else []


@app.get("/projects/{project}/analysis/documents/{document}/sections")
def list_thesis_sections(project: str, document: str, user: User):
    with db() as conn:
        count = section_document(conn, project, document, user)
        return {"pages": count, "sections": saved_sections(conn, document)}


@app.put("/projects/{project}/analysis/documents/{document}/sections")
def save_thesis_sections(project: str, document: str, request: ThesisSections, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        count = section_document(conn, project, document, user)
        used = set()
        saved = []
        if len({item.id for item in request.sections}) != len(request.sections):
            raise HTTPException(422, "Identificadores de seção repetidos.")
        for item in request.sections:
            ranges = []
            for value in item.pages.split(","):
                match = re.fullmatch(r"\s*(\d{1,4})(?:\s*[-–]\s*(\d{1,4}))?\s*", value)
                if not match:
                    raise HTTPException(422, f"Informe páginas ou intervalos válidos em {item.title}.")
                first = int(match[1])
                last = int(match[2] or match[1])
                if not 1 <= first <= last <= count:
                    raise HTTPException(422, f"As páginas de {item.title} devem estar entre 1 e {count}.")
                pages = set(range(first, last + 1))
                if used & pages:
                    raise HTTPException(422, f"Há páginas repetidas nos intervalos de {item.title}.")
                used.update(pages)
                ranges.append({"first": first, "last": last})
            saved.append({"id": item.id, "title": item.title, "ranges": sorted(ranges, key=lambda span: span["first"])})
        conn.execute("INSERT INTO thesis_sections VALUES (?,?) ON CONFLICT(document) DO UPDATE SET sections=excluded.sections",
                     (document, dump(saved)))
        return {"pages": count, "sections": saved}


def only_section_pages(pages, section):
    if not section:
        return pages
    return [page for page in pages if any(span["first"] <= page["number"] <= span["last"] for span in section["ranges"])]


@app.patch("/documents/{document}/metadata")
def update_metadata(document: str, request: Metadata, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
        if record["status"] != "ready":
            raise HTTPException(409, "A extração ainda não está disponível.")
        current = json.loads(record["metadata"])
        values = request.model_dump()
        edited = {field for field in ("title", "authors", "year", "doi") if values.get(field) != current.get(field)}
        merged = {**current, **values, "edited": sorted(set(current.get("edited") or ()) | edited)}
        if "year" in edited:
            merged.pop("years", None)
        conn.execute("UPDATE documents SET metadata=? WHERE id=?", (dump(merged), document))
        if record["kind"] in SOURCE_KINDS:
            index_summary(conn, record["project"], document, merged, document_pages(conn, document))
        return merged


@app.post("/documents/{document}/verify-doi")
def verify_doi(document: str, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
        if record["status"] != "ready" or record["kind"] != "article":
            raise HTTPException(422, "Selecione um artigo com a extração concluída.")
        metadata = json.loads(record["metadata"])
    doi = metadata.get("doi")
    if not isinstance(doi, str):
        raise HTTPException(422, "Cadastre um DOI válido antes de consultar.")
    try:
        return lookup_crossref(doi, metadata)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except CrossrefUnavailable as error:
        raise HTTPException(503, str(error)) from None


@app.post("/documents/{document}/cancel", status_code=202)
def cancel_document(document: str, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        record = document_for(conn, document, user)
        if record["format"] != "pdf" or record["chat_session"] is not None:
            raise HTTPException(422, "Selecione um PDF da biblioteca do projeto.")
        state = record["status"]
        if state in {"cancelling", "cancelled"}:
            return {"status": state}
        if state not in {"queued", "running"}:
            raise HTTPException(409, "Este PDF já saiu da fila de processamento.")
        state = "cancelled" if state == "queued" else "cancelling"
        conn.execute("UPDATE documents SET status=?,error=NULL WHERE id=?", (state, document))
        return {"status": state}


@app.post("/documents/{document}/reprocess", status_code=202)
def reprocess(document: str, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        record = document_for(conn, document, user)
        if record["status"] not in {"failed", "cancelled"}:
            raise HTTPException(409, "Apenas extrações canceladas ou com falha podem ser reenviadas.")
        conn.execute("UPDATE documents SET status='queued',error=NULL WHERE id=?", (document,))
    return {"status": "queued"}


@app.get("/documents/{document}/file")
def pdf(document: str, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
    if record["format"] != "pdf":
        raise HTTPException(404, "PDF indisponível.")
    path = original(record["project"], document, "pdf")
    return FileResponse(path, media_type="application/pdf", headers={"Cache-Control": "no-store"})


@app.get("/documents/{document}/pages/{page}")
def page_preview(document: str, page: int, user: User):
    with db() as conn:
        document_for(conn, document, user)
        page_data = conn.execute("SELECT * FROM pages WHERE document=? AND number=?", (document, page)).fetchone()
        if not page_data:
            raise HTTPException(404, "Página indisponível.")
        return dict(page_data)


@app.get("/documents/{document}/pages/{page}/highlight")
def page_highlight(document: str, page: int, start: int, end: int, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
        data = conn.execute("SELECT text FROM pages WHERE document=? AND number=?", (document, page)).fetchone()
    if not data or record["format"] != "pdf":
        raise HTTPException(404, "Página do PDF indisponível.")
    text = data["text"]
    if not 0 <= start < end <= len(text) or end - start > 4000:
        raise HTTPException(422, "Selecione um intervalo válido da página.")
    return {"rectangles": pdf_rectangles(original(record["project"], document, "pdf"), page, text, start, end)}


def revision_pages(conn, project, user, selection):
    version = document_for(conn, selection.document, user)
    if version["project"] != project:
        raise HTTPException(404, "Versão não encontrada neste projeto.")
    if version["kind"] != "thesis" or version["status"] != "ready":
        raise HTTPException(422, "Selecione duas versões da tese com extração concluída.")
    last = selection.last or conn.execute("SELECT max(number) FROM pages WHERE document=?",
                                          (selection.document,)).fetchone()[0]
    if last is None or last < selection.first:
        raise HTTPException(422, "O intervalo está fora do documento.")
    # Limit the extracted text read from SQLite before performing alignment.
    amount, size = conn.execute("""SELECT count(*),coalesce(sum(length(text)),0) FROM pages
                                   WHERE document=? AND number BETWEEN ? AND ?""",
                                (selection.document, selection.first, last)).fetchone()
    if amount != last - selection.first + 1:
        raise HTTPException(422, "O intervalo contém páginas fora do documento.")
    if size > MAX_REVISION_CHARACTERS:
        raise HTTPException(413, "Reduza o intervalo para até 150 mil caracteres em cada versão.")
    return conn.execute("""SELECT number,text,review FROM pages WHERE document=? AND number BETWEEN ? AND ?
                           ORDER BY number""", (selection.document, selection.first, last)).fetchall()


@app.post("/projects/{project}/compare-revisions")
def compare_project_revisions(project: str, request: RevisionComparison, user: User):
    if request.before.document == request.after.document:
        raise HTTPException(422, "Selecione dois documentos diferentes.")
    with db() as conn:
        conn.execute("BEGIN")
        project_for(conn, project, user)
        before = revision_pages(conn, project, user, request.before)
        after = revision_pages(conn, project, user, request.after)
    try:
        return compare_revisions(before, after)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@app.post("/projects/{project}/style-analysis")
def style_analysis(project: str, request: StyleRequest, user: User):
    with db() as conn:
        project_for(conn, project, user)
        if request.document:
            item = document_for(conn, request.document, user)
            if item["project"] != project:
                raise HTTPException(404, "Documento não encontrado.")
            if item["status"] != "ready":
                raise HTTPException(409, "Aguarde a extração do documento.")
            last = request.last or request.first
            pages = conn.execute("""SELECT number,text,review FROM pages WHERE document=?
                                    AND number BETWEEN ? AND ? ORDER BY number""",
                                 (item["id"], request.first, last)).fetchall()
            if len(pages) != last - request.first + 1:
                raise HTTPException(422, "O intervalo contém páginas fora do documento.")
        else:
            pages = [{"number": None, "text": request.text, "review": False}]
    if sum(len(page["text"]) for page in pages) > 60_000:
        raise HTTPException(413, "Selecione um intervalo com até 60 mil caracteres extraídos.")

    return inspect_pages(pages, request.profile_confirmed)


@app.get("/projects/{project}/audits")
def audits(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return [summary(dict(row)) for row in conn.execute(
            "SELECT * FROM audits WHERE project=? ORDER BY created DESC,rowid DESC", (project,)
        )]


def summary(run):
    return {**{key: run[key] for key in ("id", "document", "model", "prompt", "status", "next_part", "total", "error", "created")},
            "scope": json.loads(run["scope"]), "corpus_size": len(json.loads(run["corpus"])), "error_code": run.get("error_code")}


def previous_audit(conn, project, key, fingerprint):
    if key:
        previous = conn.execute("""SELECT r.fingerprint,r.audit,a.status FROM audit_requests r
                                  JOIN audits a ON a.id=r.audit WHERE r.project=? AND r.key=?""", (project, key)).fetchone()
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise HTTPException(409, "A chave de criação já foi utilizada com outro escopo.")
            return {"id": previous["audit"], "status": previous["status"]}
    return None


def save_audit(conn, project, document, scope, parts, bibliography, corpus, version, key, fingerprint):
    run = identifier()
    if model() and os.environ.get("LLM_BASE_URL"):
        scope = {**scope, "inference_stages": {stage: digest(stage_identity(stage)) for stage in ("claims", "judgment")}}
    conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,total)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                 (run, project, document, dump(scope), dump(corpus), bibliography, model(), version, len(parts)))
    conn.executemany("INSERT INTO audit_parts(audit,part,payload) VALUES (?,?,?)",
                     [(run, index, dump(part)) for index, part in enumerate(parts)])
    if bibliography and scope.get("mode") != "analysis":
        with institution_scope(scope.get("institution_aliases")):
            conn.execute("INSERT INTO audit_bibliography VALUES (?,?)",
                         (run, dump(bibliography_catalog(bibliography, corpus))))
    if model() and os.environ.get("LLM_BASE_URL"):
        conn.execute("INSERT INTO audit_inference VALUES (?,?)", (run, digest(inference_identity())))
    if key:
        conn.execute("INSERT INTO audit_requests VALUES (?,?,?,?)", (project, key, fingerprint, run))
    return {"id": run, "status": "queued"}


def scope_plan(conn, project, user, scope):
    own = project_for(conn, project, user)
    thesis = document_for(conn, scope.document, user)
    if thesis["project"] != project or thesis["kind"] != "thesis" or thesis["status"] != "ready":
        raise HTTPException(422, "Selecione uma tese deste projeto com extração concluída.")
    fields = scope.model_dump(exclude={"bibliography"})
    pages = document_pages(conn, scope.document)
    structured = conn.execute("SELECT text FROM bibliographies WHERE document=?", (scope.document,)).fetchone()
    supplied = scope.bibliography.strip() or (structured[0] if structured else "")
    with collect() as timings:
        parts, extracted = split_thesis(pages, {**fields, "bibliography_indices": [
            match[1] or match[2] for match in numbered_entries(supplied)]})
    if parts:
        parts[0]["plan_timings"] = timings
    if not parts:
        raise HTTPException(422, "Nenhum trecho extraível no escopo informado.")
    bibliography = (supplied or extracted).strip()
    return own, fields, parts, bibliography


def corpus_for(conn, project, thesis):
    return [doc_json(row) for row in conn.execute(
        f"""SELECT id,sha,metadata,name,kind,format FROM documents WHERE project=? AND kind IN {SOURCE_KIND_SQL} AND status='ready'
           AND sha <> (SELECT sha FROM documents WHERE id=?) ORDER BY id""",
        (project, thesis),
    )]


def citation_choices(conn, document):
    return dict(conn.execute("SELECT marker,article FROM citation_choices WHERE thesis=?", (document,)).fetchall())


def project_aliases(conn, project):
    record = conn.execute("SELECT aliases FROM project_institutions WHERE project=?", (project,)).fetchone()
    return json.loads(record[0]) if record else {}


@app.get("/projects/{project}/institution-aliases")
def get_institution_aliases(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return {"aliases": project_aliases(conn, project)}


@app.put("/projects/{project}/institution-aliases")
def set_institution_aliases(project: str, request: InstitutionSettings, user: User):
    aliases = {key.casefold(): [name.strip() for name in names] for key, names in request.aliases.items()}
    with db() as conn:
        project_for(conn, project, user)
        conn.execute("""INSERT INTO project_institutions VALUES (?,?)
                        ON CONFLICT(project) DO UPDATE SET aliases=excluded.aliases""", (project, dump(aliases)))
    return {"aliases": aliases}


@app.put("/projects/{project}/documents/{document}/bibliography")
def save_bibliography(project: str, document: str, request: BibliographyInput, user: User):
    with db() as conn:
        source = document_for(conn, document, user)
        if source["project"] != project or source["kind"] not in {"thesis", "analysis"}:
            raise HTTPException(422, "Selecione um material deste projeto.")
        conn.execute("""INSERT INTO bibliographies VALUES (?,?)
                        ON CONFLICT(document) DO UPDATE SET text=excluded.text""", (document, request.bibliography))
    return check_citations(project, document, user)


@app.get("/projects/{project}/documents/{document}/citations")
def check_citations(project: str, document: str, user: User):
    with db() as conn:
        source = document_for(conn, document, user)
        if source["project"] != project:
            raise HTTPException(422, "Selecione um material deste projeto.")
        if source["kind"] not in {"thesis", "analysis"}:
            raise HTTPException(422, "Este PDF já está na biblioteca como artigo de referência, por isso não foi "
                                     "importado de novo como material para análise. Remova-o da biblioteca e envie "
                                     "de novo, ou escolha outro material.")
        if source["status"] in {"queued", "running"}:
            raise HTTPException(422, "O material ainda está sendo extraído. Aguarde a extração terminar.")
        if source["status"] != "ready":
            raise HTTPException(422, "A extração deste material foi cancelada ou falhou. Envie o PDF de novo para "
                                     "reprocessá-lo.")
        pages = document_pages(conn, document)
        record = conn.execute("SELECT text FROM bibliographies WHERE document=?", (document,)).fetchone()
        parts, extracted = split_thesis(pages, {"bibliography_indices": [
            match[1] or match[2] for match in numbered_entries(record[0] if record else "")]})
        bibliography = (record[0] if record else "") or extracted
        with institution_scope(project_aliases(conn, project)):
            return citation_preview(parts, bibliography, corpus_for(conn, project, document),
                                    choices=citation_choices(conn, document))


@app.put("/projects/{project}/documents/{document}/citations")
def select_citation(project: str, document: str, request: CitationChoice, user: User):
    coverage = check_citations(project, document, user)
    key = citation_key(request.citation)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        article = document_for(conn, request.article, user)
        if article["project"] != project or article["kind"] not in SOURCE_KINDS or article["status"] != "ready":
            raise HTTPException(422, "Escolha um artigo disponível na biblioteca deste projeto.")
        allowed = any(citation_key(row["citation"]) == key and any(item["id"] == request.article for item in row["candidates"])
                      for row in coverage["pending"])
        previous = citation_choices(conn, document).get(key)
        if not allowed and previous != request.article:
            raise HTTPException(422, "O artigo não é uma das opções identificadas para esta referência.")
        conn.execute("""INSERT INTO citation_choices VALUES (?,?,?) ON CONFLICT(thesis,marker)
                        DO UPDATE SET article=excluded.article""", (document, key, request.article))
    return check_citations(project, document, user)


@app.get("/projects/{project}/documents/{document}/citations/doi")
def check_reference_doi(project: str, document: str, doi: str, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
        if record["project"] != project or record["kind"] not in {"thesis", "analysis"}:
            raise HTTPException(404, "Documento indisponível para conferência de referências.")
        stored = conn.execute("SELECT text FROM bibliographies WHERE document=?", (document,)).fetchone()
        pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (document,)).fetchall()
        _, plain = split_thesis(pages, {})
        bibliography = (stored[0] if stored else "") or plain
    candidate = doi.strip().casefold()
    if not DOI.fullmatch(candidate) or len(candidate) > 200:
        raise HTTPException(422, "Informe um DOI válido.")
    entries = [line for line in bibliography.splitlines() if any(item[0].casefold().rstrip(".,;)") == candidate for item in DOI.finditer(line))]
    if not entries:
        raise HTTPException(422, "Selecione um DOI presente nas referências do material.")
    try:
        result = lookup_crossref(candidate, {})
    except CrossrefUnavailable as failure:
        raise HTTPException(503, str(failure)) from None
    remote = next((row["registered"] for row in result.get("comparison", []) if row["field"] == "title"), "")
    return {"doi": candidate, "registered_title": remote,
            "status": "match" if remote and any(normalized_words(remote) in normalized_words(entry) for entry in entries) else
                      "different" if remote else result["status"]}


def provider_report(conn, project):
    try:
        selected, _, mode, reasoning = settings("judgment")
        extraction, _, _, extraction_reasoning = settings("claims")
        key = provider_check_fingerprint()
    except Paused as failure:
        return {"status": "failed", "detail": str(failure), "configured": False}
    checked = conn.execute("SELECT status,detail,checked_at FROM provider_checks WHERE project=? AND fingerprint=?",
                           (project, key)).fetchone()
    output_samples = {}
    for row in conn.execute("""SELECT model,step,output FROM usage WHERE project=? AND status='recorded'
                              AND model IN (?,?) AND step IS NOT NULL ORDER BY rowid DESC LIMIT 500""",
                            (project, selected, extraction)):
        if row["step"].startswith("provider_health"):
            continue
        output_samples.setdefault(row["step"], []).append(row["output"])
    usage_profile = {key: {"sample": len(values), "p95": sorted(values)[ceil(0.95 * len(values)) - 1]}
                     for key, values in output_samples.items()}
    return {"configured": bool(selected and os.environ.get("LLM_API_KEY", "").strip() and os.environ.get("LLM_BASE_URL", "").strip()),
            "model": selected, "extraction_model": extraction, "reasoning": reasoning or extraction_reasoning, "mode": mode,
            "output_profile": usage_profile,
            **(dict(checked) if checked else {"status": "untested"})}


def ensure_provider(conn, project):
    state = provider_report(conn, project)
    if state["status"] == "failed":
        raise HTTPException(409, state["detail"])


@app.get("/projects/{project}/llm")
def get_provider(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return provider_report(conn, project)


@app.post("/projects/{project}/llm/check")
def test_provider(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        try:
            key = provider_check_fingerprint()
        except Paused:
            return provider_report(conn, project)
    try:
        check_provider(project)
        status, detail = "ok", "O provedor devolveu a resposta esperada."
    except Paused as failure:
        status, detail = "failed", str(failure)
    with db() as conn:
        conn.execute("""INSERT INTO provider_checks(project,fingerprint,status,detail) VALUES (?,?,?,?)
                        ON CONFLICT(project,fingerprint) DO UPDATE SET status=excluded.status,detail=excluded.detail,
                        checked_at=CURRENT_TIMESTAMP""", (project, key, status, detail))
        return provider_report(conn, project)


@app.post("/projects/{project}/audits/preview")
def preview_audit(project: str, scope: Scope, user: User):
    with db() as conn:
        own, _, parts, bibliography = scope_plan(conn, project, user, scope)
        corpus = corpus_for(conn, project, scope.document)
        choices = citation_choices(conn, scope.document)
        estimate = estimate_run(conn, project, len(parts), mode="audit")
        with institution_scope(project_aliases(conn, project)):
            coverage = citation_preview(parts, bibliography, corpus, choices=choices)
    return {"parts": len(parts), "pages": len({part["page"] for part in parts}),
            "review_pages": sorted({part["page"] for part in parts if part["review"]}),
            "corpus_size": len(corpus), "has_references": bool(bibliography),
            "citation_check": coverage,
            "consent": bool(own["consent"]), "model": model(), "estimate": estimate}


@app.post("/projects/{project}/audits", status_code=202)
def queue(project: str, scope: Scope, user: User,
          idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        own = project_for(conn, project, user)
        fingerprint = digest(scope.model_dump(exclude={"citation_inheritance_paragraphs"}
                                              if scope.citation_inheritance_paragraphs == DEFAULT_INHERITANCE_PARAGRAPHS else None))
        if previous := previous_audit(conn, project, idempotency_key, fingerprint):
            return previous
        if not own["consent"]:
            raise HTTPException(409, "Autorize o envio de trechos antes de iniciar a auditoria.")
        ensure_provider(conn, project)
        _, fields, parts, bibliography = scope_plan(conn, project, user, scope)
        corpus = corpus_for(conn, project, scope.document)
        fields["citation_choices"] = citation_choices(conn, scope.document)
        fields["institution_aliases"] = project_aliases(conn, project)
        fields["estimate"] = estimate_run(conn, project, len(parts), mode="audit")
        return save_audit(conn, project, scope.document, fields, parts, bibliography, corpus, PROMPT_VERSION,
                          idempotency_key, fingerprint)


@app.post("/projects/{project}/analysis/preview")
def estimate_analysis(project: str, selection: ComparisonRequest, user: User):
    with db() as conn:
        record = document_for(conn, selection.document, user)
        if record["project"] != project or record["kind"] not in {"thesis", "analysis"} or record["status"] != "ready":
            raise HTTPException(422, "Selecione um material já extraído deste projeto.")
        section = next((item for item in saved_sections(conn, selection.document) if item["id"] == selection.section_id), None)
        if selection.section_id and not section:
            raise HTTPException(422, "Salve a seção para estimar a análise.")
        pages = document_pages(conn, selection.document)
        selected = only_section_pages(pages, section)
        if selection.sources:
            parts = list(passages(selected, 1400))
        else:
            structured = conn.execute("SELECT text FROM bibliographies WHERE document=?", (selection.document,)).fetchone()
            bibliography = selection.bibliography or (structured[0] if structured else "")
            if section and not bibliography:
                _, bibliography = split_thesis(pages, {})
            parts, extracted = split_thesis(selected, {"section": section,
                                                      "bibliography_indices": [match[1] or match[2] for match in numbered_entries(bibliography)],
                                                      "citation_inheritance_paragraphs": selection.citation_inheritance_paragraphs}, size=1400)
            with institution_scope(project_aliases(conn, project)):
                coverage = citation_preview(parts, bibliography or extracted, corpus_for(conn, project, selection.document),
                                            choices=citation_choices(conn, selection.document))
            return {**estimate_run(conn, project, len(parts)), "citation_check": coverage}
        return estimate_run(conn, project, len(parts))


@app.post("/projects/{project}/analysis", status_code=202)
def queue_comparison(project: str, selection: ComparisonRequest, user: User,
                     idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        own = project_for(conn, project, user)
        section = None
        if selection.section_id:
            section_document(conn, project, selection.document, user)
            section = next((item for item in saved_sections(conn, selection.document) if item["id"] == selection.section_id), None)
            if not section:
                raise HTTPException(422, "Salve a seção antes de iniciar a análise.")
        fields = selection.model_dump(exclude={"citation_inheritance_paragraphs"}
                                      if selection.citation_inheritance_paragraphs == DEFAULT_INHERITANCE_PARAGRAPHS else None)
        fingerprint = digest([COMPARISON_VERSION, selection.model_dump(include={"document", "sources"})] if selection.sources
                             else [DEEP_VERSION, fields, section])
        if previous := previous_audit(conn, project, idempotency_key, fingerprint):
            return previous
        auto_corpus = corpus_for(conn, project, selection.document) if selection.sources is None else []
        if (selection.sources or auto_corpus) and not own["consent"]:
            raise HTTPException(409, "Autorize o envio de trechos antes de iniciar a análise.")
        if selection.sources or auto_corpus:
            ensure_provider(conn, project)
        corpus = []
        for doc in (selection.document, *(selection.sources or [])):
            document = document_for(conn, doc, user)
            if document["project"] != project or document["chat_session"] is not None or document["status"] != "ready":
                raise HTTPException(422, "Selecione documentos deste projeto com extração concluída.")
            doc_pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (doc,)).fetchall()
            checked = only_section_pages(doc_pages, section if doc == selection.document else None)
            if any(page["review"] for page in checked) or not any(page["text"].strip() for page in checked):
                raise HTTPException(422, f"{document['name']} tem páginas que exigem revisão. Envie uma versão com texto extraível ou cole a transcrição.")
            corpus.append({key: document[key] for key in ("id", "name", "kind", "format", "sha")} | {"pages": len(doc_pages)})
        target, *sources = corpus
        pages = document_pages(conn, target["id"])
        selected_pages = only_section_pages(pages, section)
        if selection.sources is None:
            structured = conn.execute("SELECT text FROM bibliographies WHERE document=?", (target["id"],)).fetchone()
            bibliography = selection.bibliography.strip() or (structured["text"] if structured else "")
            if section and not bibliography:
                _, bibliography = split_thesis(pages, {})
            parts, extracted = split_thesis(selected_pages, {"section": section,
                                                            "bibliography_indices": [match[1] or match[2]
                                                                                     for match in numbered_entries(bibliography)],
                                                            "citation_inheritance_paragraphs": selection.citation_inheritance_paragraphs},
                                            size=1400)
        else:
            parts = list(passages(selected_pages, 1400))
        if not parts:
            raise HTTPException(422, "O material não contém texto extraível para comparar.")
        scope = {"first": 1, "last": target["pages"], "chapter": "", "paragraph_first": 1, "paragraph_last": len(parts)}
        if selection.sources is None:
            material_kind = target["kind"] if target["kind"] in {"thesis", "article"} else "other"
            sample = "\n".join(page["text"][:3000] for page in pages[:4])
            scope.update(mode="deep", profile_confirmed=selection.profile_confirmed,
                         citation_inheritance_paragraphs=selection.citation_inheritance_paragraphs, citation_only=selection.citation_only,
                         profile=selection.profile,
                         citation_choices=citation_choices(conn, selection.document),
                         institution_aliases=project_aliases(conn, project),
                         estimate=estimate_run(conn, project, len(parts)) if auto_corpus else {"parts": len(parts), "sample": 0, "cost_usd": 0, "seconds": None},
                         material_kind="thesis" if section else selection.material_kind or material_kind,
                         language=selection.language or identify_language(sample))
            if section:
                scope.update(section=section, first=selected_pages[0]["number"], last=selected_pages[-1]["number"])
            bibliography = bibliography or extracted
            return save_audit(conn, project, target["id"], scope, parts, bibliography, auto_corpus, DEEP_VERSION, idempotency_key, fingerprint)
        batches = sum(1 for _ in source_batches(conn, sources))
        if not batches:
            raise HTTPException(422, "As fontes não contêm texto extraível para comparar.")
        scope.update(mode="analysis", source_pages=sum(source["pages"] for source in sources), source_batches=batches)
        return save_audit(conn, project, target["id"], scope, parts, "", sources, COMPARISON_VERSION, idempotency_key, fingerprint)


@app.get("/audits/{audit}")
def audit_status(audit: str, user: User):
    with db() as conn:
        run = audit_for(conn, audit, user)
        return {**summary(run), "progress": audit_progress(conn, audit, run["status"])}


@app.post("/audits/{audit}/retry-locations", status_code=202)
def retry_audit_locations(audit: str, user: User, part: int | None = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = audit_for(conn, audit, user)
        project = previous["project"]
        fingerprint = digest(["retry-locations", audit] if part is None else ["retry-locations", audit, part])
        key = f"retry-locations:{audit}" if part is None else f"retry-locations:{audit}:{part}"
        if existing := previous_audit(conn, project, key, fingerprint):
            return existing
        scope = json.loads(previous["scope"])
        if previous["status"] not in {"completed", "concluida_com_pendencias"}:
            raise HTTPException(409, "Selecione uma análise concluída.")
        if not project_for(conn, project, user)["consent"]:
            raise HTTPException(409, "Autorize o envio de trechos para reprocessar a análise.")
        ensure_provider(conn, project)
        pending = conn.execute("""
            SELECT r.part,r.claim_id,r.payload FROM results r WHERE audit=? AND review IS NULL AND (? IS NULL OR part=?)
                AND (json_extract(r.payload,'$.extraction_status')='localizacao_nao_confirmada'
                     OR json_extract(r.payload,'$.extraction_issue') IS NOT NULL
                     OR json_extract(r.payload,'$.processing_status')='falha_tecnica') ORDER BY part
        """, (audit, part, part)).fetchall()
        if not pending:
            raise HTTPException(409, "Esta análise não tem pendências para reprocessar.")
        affected = {row["part"] for row in pending}
        parts = conn.execute("SELECT part,payload,drafts FROM audit_parts WHERE audit=? ORDER BY part", (audit,)).fetchall()
        payloads = [json.loads(row["payload"]) for row in parts]
        to_redraft = {row["part"] for row in pending if (outcome := json.loads(row["payload"])).get("extraction_issue")
                      or outcome.get("extraction_status") in {"localizacao_nao_confirmada","falha_tecnica"}}
        for index in to_redraft:
            payloads[index]["retry_extraction"] = True
        scope["estimate"] = estimate_run(conn, project, len(affected))
        created = save_audit(conn, project, previous["document"], scope, payloads, previous["bibliography"],
                             json.loads(previous["corpus"]), previous["prompt"], key, fingerprint)
        new = created["id"]
        conn.execute("""INSERT INTO results(audit,claim_id,part,payload,review)
                        SELECT ?,claim_id,part,payload,review FROM results WHERE audit=?
                        AND claim_id NOT IN (SELECT value FROM json_each(?))""",
                     (new, audit, dump([row["claim_id"] for row in pending])))
        for row in parts:
            if row["part"] in to_redraft:
                continue
            drafts = row["drafts"]
            if row["part"] not in affected and drafts is None:
                drafts = dump([])
            if drafts is not None:
                conn.execute("UPDATE audit_parts SET drafts=? WHERE audit=? AND part=?", (drafts, new, row["part"]))
        conn.execute("""INSERT INTO claim_steps(audit,claim_id,step,key,status,payload,attempts,updated,not_before)
                        SELECT ?,claim_id,step,key,status,payload,attempts,updated,not_before FROM claim_steps
                        WHERE audit=? AND status='completed' AND key!=''""", (new, audit))
        conn.execute("""INSERT INTO audit_feedback SELECT ?,f.claim_id,f.payload FROM audit_feedback f
                        JOIN results r ON r.audit=? AND r.claim_id=f.claim_id WHERE f.audit=?""", (new, new, audit))
        conn.execute("UPDATE audits SET next_part=? WHERE id=?", (min(affected), new))
        return created


@app.post("/audits/{audit}/{action}", status_code=202)
def control(audit: str, user: User, action: Literal["cancel", "resume"]):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = audit_for(conn, audit, user)
        if action == "cancel" and run["status"] in {"running", "queued", "paused", "retry_wait", "aguardando_provedor"}:
            changed = "cancelled"
        elif action == "resume" and run["status"] in {"paused", "failed", "cancelled", "aguardando_provedor", "retry_wait"}:
            changed = "queued"
        else:
            raise HTTPException(409, "A ação não é válida no estado atual.")
        conn.execute("UPDATE audits SET status=?,error=NULL,updated=CURRENT_TIMESTAMP WHERE id=?", (changed, audit))
        transition(conn, audit, changed)
    return {"status": changed}


def report(conn, run):
    results = []
    technical = {}
    sections = saved_sections(conn, run["document"])
    scope = json.loads(run["scope"])
    for row in conn.execute("""SELECT r.part,r.payload,r.review,f.payload AS feedback FROM results r
                            LEFT JOIN audit_feedback f ON f.audit=r.audit AND f.claim_id=r.claim_id
                            WHERE r.audit=? ORDER BY r.part,r.claim_id""", (run["id"],)):
        result = json.loads(row["payload"])
        if ("citation_origin" not in result and scope.get("mode") != "analysis" and result.get("citation")
                and quote_span(result.get("quote", ""), result["citation"])):
            result.update(citation_origin="explicita", citation_reason="Marcador bibliográfico no trecho original.")
        result["part"] = row["part"]
        page = result.get("location", {}).get("page", 0)
        result["chapter"] = scope.get("chapter") or next((section["title"] for section in sections
            if any(first["first"] <= page <= first["last"] for first in section["ranges"])), "Sem seção definida")
        issue = result.get("extraction_issue")
        if issue or result.get("extraction_status") == "localizacao_nao_confirmada":
            issue = issue or "span_invalido"
            technical.setdefault(row["part"], set()).add(issue)
            result["extraction_detail"] = EXTRACTION_MESSAGES.get(issue)
        result["review"] = json.loads(row["review"]) if row["review"] else None
        result["feedback"] = json.loads(row["feedback"]) if row["feedback"] else None
        result["extraction_confidence"] = extraction_confidence(result)
        if "confidence" not in result:
            result["confidence"] = estimate_confidence(
                result["verdict"], result["evidence"], cited=bool(result.get("citation")),
                pending=bool(result.get("missing_information") or result.get("numbers_to_review")),
            )
        results.append(result)
    progress = conn.execute("""SELECT count(*) pages_in_scope,
                                count(CASE WHEN pending=0 THEN 1 END) pages_processed
                                FROM (SELECT sum(part >= ?) pending FROM audit_parts WHERE audit=?
                                      GROUP BY json_extract(payload,'$.page'))""",
                            (run["next_part"], run["id"])).fetchone()
    if progress["pages_in_scope"]:
        pages_in_scope, pages_processed = progress
    else:
        pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (run["document"],)).fetchall()
        parts, _ = split_thesis(pages, json.loads(run["scope"]), legacy=True)
        processed = {part["page"] for part in parts[:run["next_part"]]}
        unfinished = {part["page"] for part in parts[run["next_part"]:]}
        pages_in_scope = len(processed | unfinished)
        pages_processed = len(processed - unfinished)
    usage = dict(conn.execute("""SELECT coalesce(sum(input),0) input,coalesce(sum(output),0) output,
                              coalesce(sum(cost),0.0) cost_usd, count(*) calls,
                              count(CASE WHEN status IN ('pending','unknown') THEN 1 END) unconfirmed_calls,
                              coalesce(sum(CASE WHEN status IN ('pending','unknown') THEN reserved ELSE 0 END),0) reserved_usd,
                              count(CASE WHEN status IN ('failed','unknown','released') THEN 1 END) failed_calls
                              FROM usage WHERE project=? AND run=?""",
                              (run["project"], run["id"])).fetchone())
    literal = conn.execute("""SELECT coalesce(json_extract(payload,'$.literal_matches'),
                                CASE WHEN json_type(payload,'$.literal_overlap')='object'
                                     THEN json_array(json_extract(payload,'$.literal_overlap')) ELSE '[]' END)
                              FROM audit_parts WHERE audit=? AND (json_type(payload,'$.literal_matches') IS NOT NULL
                                OR json_type(payload,'$.literal_overlap') IS NOT NULL) ORDER BY part""", (run["id"],)).fetchall()
    details = {**summary(run), "progress": audit_progress(conn, run["id"], run["status"])}
    catalog = conn.execute("SELECT entries FROM audit_bibliography WHERE audit=?", (run["id"],)).fetchone()
    if catalog:
        details["bibliography_coverage"] = bibliography_coverage(json.loads(catalog[0]))
    if details["scope"].get("mode") == "analysis":
        details["sources"] = json.loads(run["corpus"])
        if run["status"] in {"completed", "concluida_com_pendencias"}:
            details["comparison"] = comparison_summary(results)
    if details["scope"].get("mode") == "deep":
        articles = {item["id"]: item["metadata"] for item in json.loads(run["corpus"])}
        evidenced = {evidence["document"]: evidence for item in results for evidence in item["evidence"]}
        details["articles"] = [{**source, "title": articles[document].get("title"), "doi": articles[document].get("doi")}
                               for document, source in evidenced.items() if document in articles]
        if run["status"] in {"completed", "concluida_com_pendencias"}:
            details["comparison"] = comparison_summary(results)
            pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (run["document"],))
            scope = details["scope"]
            details["style"] = inspect_pages(only_section_pages(pages, scope.get("section")),
                                             scope.get("profile_confirmed", False) and scope.get("language") == "pt")
    fallback_percent = round(100 * len(technical) / run["total"], 1) if run["total"] else 0
    unresolved = [(row.get("citation", ""), entry) for row in results for entry in row.get("citation_diagnostics", [])]
    reasons = Counter(entry["reason"] for _, entry in unresolved)
    markers = Counter(entry.get("citation") or marker for marker, entry in unresolved)
    checked = [row for row in results if row.get("citation")]
    payload = {**details, "metrics": metrics(results),
               "unlocated_citations": {"reasons": dict(reasons), "frequent": markers.most_common(10),
                                      "claims_with_citation": len(checked),
                                      "claims_with_source": sum(bool(row.get("citation_documents")) for row in checked)}, "pending_review": sum(
        r["needs_review"] and not r["review"] for r in results
    ), "pages_processed": pages_processed, "pages_in_scope": pages_in_scope,
        "results": results, "usage": usage, "technical_health": {
             "affected_parts": len(technical), "affected_claims": sum(row.get("processing_status") == "falha_tecnica" for row in results),
            "percentage": fallback_percent, "alert": fallback_percent > 5,
            "issues": {key: sum(key in issue for issue in technical.values()) for key in EXTRACTION_MESSAGES
                       if any(key in issue for issue in technical.values())}}, "literal_check": {
            "checked_parts": len(literal), "matches": [item for row in literal for item in json.loads(row[0])],
            "excluded": scope.get("literal_excluded", [])},
        "reviewed_metrics": metrics([{"verdict": r["review"]["verdict"]} for r in results if r["review"]])}
    if run["status"] == "completed" and scope.get("mode") != "analysis":
        pilot = conn.execute("SELECT payload FROM audit_pilot WHERE audit=?", (run["id"],)).fetchone()
        payload["pilot"] = evaluate_pilot(payload, json.loads(pilot[0]) if pilot else None)
    return payload


@app.get("/audits/{audit}/results")
def results(audit: str, user: User):
    with db() as conn:
        conn.execute("BEGIN")
        return report(conn, audit_for(conn, audit, user))


@app.get("/audits/{audit}/results/{claim}/complementary")
def extra_sources(audit: str, claim: str, user: User):
    from .retrieval import retrieve

    with db() as conn:
        run = audit_for(conn, audit, user)
        row = conn.execute("SELECT payload FROM results WHERE audit=? AND claim_id=?", (audit, claim)).fetchone()
        if not row:
            raise HTTPException(404, "Afirmação não encontrada.")
    result = json.loads(row[0])
    if not result.get("complementary_pending"):
        return result.get("complementary", [])
    included = set(result.get("citation_documents", []))
    docs = [item["id"] for item in json.loads(run["corpus"]) if item["id"] not in included]
    passages = retrieve(run["project"], result["claim"], docs, 20, 6, allow_lexical_fallback=True, rerank=False)
    related = {}
    for row in passages:
        related.setdefault(row["document"], {key: row[key] for key in ("document", "name", "page", "format") if key in row})
    return list(related.values())


@app.put("/audits/{audit}/results/{claim}/feedback")
def save_verdict_feedback(audit: str, claim: str, request: VerdictFeedback, user: User):
    with db() as conn:
        run = audit_for(conn, audit, user)
        if run["status"] != "completed" or not conn.execute("SELECT 1 FROM results WHERE audit=? AND claim_id=?", (audit, claim)).fetchone():
            raise HTTPException(409, "A avaliação estará disponível em uma auditoria concluída.")
        conn.execute("""INSERT INTO audit_feedback VALUES (?,?,?) ON CONFLICT(audit,claim_id)
                        DO UPDATE SET payload=excluded.payload""", (audit, claim, dump(request.model_dump())))
    return request.model_dump()


@app.put("/audits/{audit}/pilot")
def record_pilot(audit: str, request: PilotRecord, user: User):
    with db() as conn:
        run = audit_for(conn, audit, user)
        if run["status"] != "completed":
            raise HTTPException(409, "Conclua a análise antes de registrar o piloto.")
        conn.execute("""INSERT INTO audit_pilot VALUES (?,?) ON CONFLICT(audit) DO UPDATE SET payload=excluded.payload""",
                     (audit, dump(request.model_dump())))
        return report(conn, run)["pilot"]


@app.put("/audits/{audit}/results/{claim}/review")
def review(audit: str, claim: str, request: Review, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = audit_for(conn, audit, user)
        record = conn.execute("SELECT payload FROM results WHERE audit=? AND claim_id=?", (audit, claim)).fetchone()
        if not record:
            raise HTTPException(404, "Afirmação não encontrada.")
        evidence = request.evidence
        verified = None
        if evidence:
            match = conn.execute(f"""SELECT d.name,p.text,p.printed,p.review FROM pages p
                                    JOIN documents d ON d.id=p.document WHERE d.project=? AND d.id=?
                                    AND d.kind IN {SOURCE_KIND_SQL} AND d.status='ready' AND p.number=?""",
                                 (run["project"], evidence.document, evidence.page)).fetchone()
            if not match or evidence.quote not in match["text"]:
                raise HTTPException(422, "O trecho literal não foi encontrado nessa página de um artigo do projeto.")
            start = match["text"].index(evidence.quote)
            verified = {**evidence.model_dump(), "name": match["name"], "printed": match["printed"],
                        "start": start, "end": start + len(evidence.quote), "review_required": bool(match["review"])}
        if request.verdict != "indeterminada" and not (verified or json.loads(record[0])["evidence"]):
            raise HTTPException(422, "Uma classificação conclusiva exige evidência registrada.")
        reviewed = {"verdict": request.verdict, "note": request.note, "evidence": verified,
                    "reviewer": user, "reviewed_at": datetime.now(UTC).isoformat(), "false_positive": request.false_positive}
        conn.execute("UPDATE results SET review=? WHERE audit=? AND claim_id=?", (dump(reviewed), audit, claim))
    return reviewed


@app.get("/audits/{audit}/diagnostic")
def diagnostic(audit: str, user: User):
    """Diagnostic report of one analysis (results, failures, model calls, timings and log errors) in Markdown."""
    with db() as conn:
        audit_for(conn, audit, user)
    from .run_report import report as diagnostic_report
    return Response(diagnostic_report(audit), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="thesys-diagnostico-{audit}.md"'})


@app.get("/audits/{audit}/export/{format}")
def export(audit: str, format: Literal["csv", "json", "pdf", "docx", "pdf-annotated"], user: User, chapter: str | None = None):
    with db() as conn:
        conn.execute("BEGIN")
        data = report(conn, audit_for(conn, audit, user))
        if format == "pdf-annotated":
            record = document_for(conn, data["document"], user)
            if record["format"] != "pdf":
                raise HTTPException(422, "O material original precisa estar em PDF para receber anotações.")
            path = original(record["project"], record["id"], "pdf")
            pages = dict(conn.execute("SELECT number,text FROM pages WHERE document=?", (record["id"],)).fetchall())
    if chapter is not None:
        rows = [row for row in data["results"] if row["chapter"] == chapter]
        if not rows:
            raise HTTPException(404, "Capítulo sem achados para exportar.")
        data["results"] = rows
        data["metrics"] = metrics(rows)
        data["pages_processed"] = data["pages_in_scope"] = len({row["location"]["page"] for row in rows})
    suffix = "-anotado.pdf" if format == "pdf-annotated" else f".{format}"
    headers = {"Content-Disposition": f'attachment; filename="thesys-{audit}{suffix}"'}
    if format == "pdf-annotated":
        return Response(render_annotated_pdf(path, pages, data["results"]), media_type="application/pdf", headers=headers)
    if format == "json":
        return JSONResponse(data, headers=headers)
    if format in {"pdf", "docx"}:
        body, media_type = render_report(data, format)
        return Response(body, media_type=media_type, headers=headers)
    out = io.StringIO()
    writer = csv.writer(out)
    fields = ("claim", "citation", "verdict", "rationale", "location", "evidence", "recommendation", "review",
              "citation_origin", "citation_reason", "citation_mention", "citation_location")
    writer.writerow((*fields, "confidence_score", "confidence_level", "confidence_factors", "scope_match", "target_excerpt"))
    for row in data["results"]:
        values = [value if isinstance(value := row.get(key, ""), str) else dump(value) for key in fields]
        confidence = row["confidence"]
        values.extend([str(confidence["score"]) if confidence["score"] is not None else "",
                       confidence["level"], " | ".join(confidence["factors"]),
                       row.get("scope_match") or "", row.get("quote") or ""])
        writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value for value in values])
    return Response(out.getvalue(), media_type="text/csv", headers=headers)


@app.get("/projects/{project}/chat")
def history(project: str, user: User, response: Response):
    with db() as conn:
        conn.execute("BEGIN")
        project_for(conn, project, user)
        session = active_chat(conn, project)
        response.headers[CHAT_SESSION_HEADER] = session
        rows = conn.execute("SELECT id,question,response FROM chat WHERE session=? ORDER BY id DESC LIMIT 100", (session,))
        return list(reversed(chat_turns(rows)))


def active_chat(conn, project, expected=None):
    session = conn.execute("SELECT id FROM chat_sessions WHERE project=? AND archived_at IS NULL", (project,)).fetchone()
    if session is None or (expected is not None and expected != session["id"]):
        raise HTTPException(409, "A conversa atual mudou. Atualize o chat e tente novamente.")
    return session["id"]


def chat_turns(rows):
    return [{"id": row["id"], "question": row["question"], "response": json.loads(row["response"])} for row in rows]


ARCHIVE_COLUMNS = """s.id,strftime('%Y-%m-%dT%H:%M:%SZ',s.archived_at) AS archived_at,
                     strftime('%Y-%m-%dT%H:%M:%SZ',s.archived_at,'+30 days') AS expires_at,
                     (SELECT substr(question,1,100) FROM chat WHERE session=s.id ORDER BY id LIMIT 1) AS title"""


@app.get("/projects/{project}/chat/archive")
def chat_archive(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return [dict(row) for row in conn.execute(f"""SELECT {ARCHIVE_COLUMNS} FROM chat_sessions s
                    WHERE s.project=? AND s.archived_at > datetime('now', ?) ORDER BY s.archived_at DESC,s.rowid DESC""",
                                                   (project, CHAT_RETENTION))]


@app.get("/projects/{project}/chat/archive/{session}")
def archived_chat(project: str, session: str, user: User):
    with db() as conn:
        conn.execute("BEGIN")
        project_for(conn, project, user)
        archived = conn.execute(f"""SELECT {ARCHIVE_COLUMNS} FROM chat_sessions s
                      WHERE s.project=? AND s.id=? AND s.archived_at > datetime('now', ?)""",
                                (project, session, CHAT_RETENTION)).fetchone()
        if archived is None:
            raise HTTPException(404, "Conversa arquivada indisponível ou expirada.")
        messages = chat_turns(conn.execute("SELECT id,question,response FROM chat WHERE session=? ORDER BY id", (session,)))
        return {**dict(archived), "messages": messages, "sources": chat_sources(conn, session)}


@app.post("/projects/{project}/chat/archive", status_code=201)
def archive_chat(project: str, user: User, expected: ChatSessionHeader = None):
    check_project(project, user)
    with pdf_upload_lock(project), db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        session = active_chat(conn, project, expected)
        if not conn.execute("SELECT 1 FROM chat WHERE session=? UNION ALL SELECT 1 FROM documents WHERE chat_session=? LIMIT 1",
                            (session, session)).fetchone():
            raise HTTPException(409, "A conversa atual ainda está vazia.")
        conn.execute("UPDATE chat_sessions SET archived_at=CURRENT_TIMESTAMP WHERE id=?", (session,))
        return {"session": create_chat_session(conn, project)}


def chat_sources(conn, session):
    sources = []
    for row in conn.execute("""SELECT * FROM documents WHERE chat_session=? AND chat_removed=0
                              ORDER BY rowid DESC""", (session,)):
        path = original(row["project"], row["id"], row["format"])
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = None
        sources.append({**doc_json(row), "size_bytes": size})
    return sources


def project_chat(project, user, expected):
    with db() as conn:
        project_for(conn, project, user)
        return active_chat(conn, project, expected)


@app.get("/projects/{project}/chat/sources")
def current_chat_sources(project: str, user: User, expected: ChatSessionHeader = None):
    with db() as conn:
        conn.execute("BEGIN")
        project_for(conn, project, user)
        return chat_sources(conn, active_chat(conn, project, expected))


@app.post("/projects/{project}/chat/sources/files", status_code=202)
async def attach_chat_files(project: str, user: User, request: Request, expected: ChatSessionHeader = None):
    session = await run_in_threadpool(project_chat, project, user, expected)
    return await receive_documents(project, user, request, session)


@app.post("/projects/{project}/chat/sources/text", status_code=202)
def attach_chat_text(project: str, user: User, request: ChatSourceText, expected: ChatSessionHeader = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        session = active_chat(conn, project, expected)
        return save(conn, project, "chat", "txt", request.name, request.text.encode(), session=session)


@app.delete("/projects/{project}/chat/sources/{document}", status_code=204)
def remove_chat_source(project: str, document: str, user: User, expected: ChatSessionHeader = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        session = active_chat(conn, project, expected)
        removed = conn.execute("""UPDATE documents SET chat_removed=1 WHERE id=? AND project=? AND chat_session=?""",
                               (document, project, session)).rowcount
        if not removed:
            raise HTTPException(404, "Material não encontrado nesta conversa.")
    return Response(status_code=204)


@app.post("/projects/{project}/chat")
def chat(project: str, request: ChatRequest, user: User, accept: Annotated[str, Header()] = "",
         expected: ChatSessionHeader = None, prefer: Annotated[str, Header()] = "",
         idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None):
    asynchronous = prefer.strip().lower() == "respond-async"
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owned = project_for(conn, project, user)
        session = active_chat(conn, project, expected)
        if asynchronous and idempotency_key:
            previous = conn.execute("SELECT id,payload FROM chat_jobs WHERE session=? AND request_key=?",
                                    (session, idempotency_key)).fetchone()
            if previous:
                saved = json.loads(previous["payload"])
                if (saved["question"], saved["language"]) != (request.question, request.language):
                    raise HTTPException(409, "Esta solicitação já foi usada com outra pergunta.")
                return JSONResponse({"job": previous["id"]}, status_code=202)
        if conn.execute("""SELECT 1 FROM documents WHERE chat_session=? AND chat_removed=0
                          AND status IN ('queued','running') LIMIT 1""",
                        (session,)).fetchone():
            raise HTTPException(409, "Aguarde a indexação do material desta conversa antes de enviar a pergunta.")
        docs = [row[0] for row in conn.execute(
            f"""SELECT id FROM documents WHERE project=? AND status='ready' AND chat_session IS NULL
               AND kind IN {CHAT_KNOWLEDGE_KIND_SQL}""", (project,)
        )]
        materials = [row[0] for row in conn.execute("""SELECT id FROM documents WHERE chat_session=?
                                                     AND status='ready' AND chat_removed=0 ORDER BY rowid""", (session,))]
        aliases = project_aliases(conn, project)
        if asynchronous:
            job = identifier()
            payload = {"question": request.question, "language": request.language, "documents": docs,
                       "materials": materials, "institution_aliases": aliases}
            conn.execute("INSERT INTO chat_jobs(id,project,session,request_key,payload) VALUES (?,?,?,?,?)",
                         (job, project, session, idempotency_key or job, dump(payload)))
            return JSONResponse({"job": job}, status_code=202)

    def answer():
        result = answer_chat(project, session, request.question, request.language, docs, bool(owned["consent"]),
                             identifier(), materials=materials, aliases=aliases)
        with db() as conn:
            record_chat(conn, project, session, request.question, result)
        return result

    if accept.strip().lower() == "application/json":
        return answer()

    def events():
        yield "data: " + dump({"type": "progress"}) + "\n\n"
        yield "data: " + dump({"type": "answer", **answer()}) + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/projects/{project}/chat/jobs/{job}")
def chat_job(project: str, job: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        row = conn.execute("""SELECT j.status,j.error,c.response FROM chat_jobs j JOIN chat_sessions s ON s.id=j.session
                            LEFT JOIN chat c ON c.id=j.turn WHERE j.id=? AND j.project=?
                            AND (s.archived_at IS NULL OR s.archived_at > datetime('now', ?))""",
                           (job, project, CHAT_RETENTION)).fetchone()
        if row is None:
            raise HTTPException(404, "Pergunta indisponível ou expirada.")
        return {"status": row["status"], "error": row["error"],
                "response": json.loads(row["response"]) if row["response"] is not None else None}

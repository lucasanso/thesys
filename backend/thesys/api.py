import csv
import fcntl
import hashlib
import hmac
import io
import json
import os
import shutil
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .audit import CLASSES, Quote, citation_preview, literal_evidence, metrics, split_thesis
from .crossref import CrossrefUnavailable, lookup as lookup_crossref
from .db import db, dump, identifier, initialize, original
from .llm import (PROMPT_VERSION, STRING, Paused, array, cached_response, call, digest,
                  inference_identity, model, object_schema, save_response)
from .retrieval import clear_vectors, retrieve
from .revision import MAX_CHARACTERS as MAX_REVISION_CHARACTERS, compare as compare_revisions
from .style_analysis import MIN_SENTENCES, MIN_WORDS, VERSION as STYLE_VERSION, configured_calibration, inspect_excerpt, windows

MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "25")) * 1024 * 1024
MAX_FILES = 100
PDF_BATCH_BUSY = "Aguarde a conclusão do lote de PDFs deste projeto para enviar outro."
TRIMMED = Annotated[str, StringConstraints(strip_whitespace=True)]


@asynccontextmanager
async def lifespan(_):
    initialize()
    yield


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
                          WHERE d.id=? AND p.owner=?""", (document, user)).fetchone()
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


class Metadata(BaseModel):
    title: TRIMMED = Field(min_length=1, max_length=350)
    authors: str = Field(default="", max_length=350)
    year: int | None = Field(default=None, ge=1000, le=2200)
    doi: str | None = Field(default=None, pattern=r"^10\.\d{4,9}/\S+$", max_length=200)


class Scope(BaseModel):
    document: str
    first: int = Field(default=1, ge=1, le=1500)
    last: int = Field(default=1500, ge=1, le=1500)
    paragraph_first: int = Field(default=1, ge=1)
    paragraph_last: int = Field(default=50000, ge=1)
    chapter: TRIMMED = Field(default="", max_length=120)
    bibliography: str = Field(default="", max_length=280_000)
    context: str = Field(default="", max_length=800)

    @model_validator(mode="after")
    def ordered(self):
        if self.first > self.last or self.paragraph_first > self.paragraph_last:
            raise ValueError("Informe um intervalo em ordem crescente.")
        return self


class ChatRequest(BaseModel):
    question: TRIMMED = Field(min_length=1, max_length=2000)
    language: str = Field(default="português", min_length=2, max_length=40)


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
    verdict: Literal["sustentada", "parcial", "contraditória", "não sustentada", "indeterminada"]
    note: TRIMMED = Field(min_length=1, max_length=1000)
    evidence: ReviewEvidence | None = None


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
        return project_for(conn, project, user)


@app.patch("/projects/{project}")
def consent(project: str, request: Consent, user: User):
    with db() as conn:
        project_for(conn, project, user)
        conn.execute("UPDATE projects SET consent=? WHERE id=?", (request.consent, project))
        return project_for(conn, project, user)


@app.delete("/projects/{project}", status_code=204)
def delete_project(project: str, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        if any(conn.execute(f"SELECT 1 FROM {table} WHERE project=? AND status='running'", (project,)).fetchone()
               for table in ("documents", "audits")):
            raise HTTPException(409, "Aguarde a tarefa em execução antes de excluir o projeto.")
        clear_vectors(project)
        folder = original(project, "", "pdf").parent
        if folder.exists():
            shutil.rmtree(folder)
        conn.execute("""UPDATE retired_spend SET cost=cost+(
                       SELECT coalesce(sum(CASE WHEN status IN ('pending','unknown') THEN reserved ELSE cost END),0)
                       FROM usage WHERE project=?) WHERE singleton=1""", (project,))
        conn.execute("DELETE FROM lexical WHERE project=?", (project,))
        conn.execute("DELETE FROM projects WHERE id=?", (project,))
    return Response(status_code=204)


def doc_json(row):
    return {**dict(row), "metadata": json.loads(row["metadata"])}


@app.get("/projects/{project}/documents")
def documents(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return [doc_json(row) for row in conn.execute(
            "SELECT * FROM documents WHERE project=? ORDER BY created DESC,rowid DESC", (project,)
        )]


def save(conn, project, kind, format, name, content):
    sha = hashlib.sha256(content).hexdigest()
    if format == "pdf":
        existing = conn.execute("""SELECT * FROM documents WHERE project=? AND format='pdf' AND sha=?
                                   ORDER BY (kind=?) DESC, rowid LIMIT 1""", (project, sha, kind)).fetchone()
    else:
        existing = conn.execute("SELECT * FROM documents WHERE project=? AND kind=? AND sha=?",
                                (project, kind, sha)).fetchone()
    if existing:
        return {**doc_json(existing), "duplicate": True}
    doc = identifier()
    destination = original(project, doc, format)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stream = destination.open("xb")
    try:
        with stream:
            stream.write(content)
        destination.chmod(0o600)
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha) VALUES (?,?,?,?,?,?)",
                     (doc, project, kind, format, name, sha))
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return doc_json(conn.execute("SELECT * FROM documents WHERE id=?", (doc,)).fetchone())


@app.post("/projects/{project}/documents", status_code=202)
async def upload(project: str, user: User, request: Request):
    await run_in_threadpool(check_project, project, user)
    limit = MAX_FILES * MAX_UPLOAD + 1024 * 1024
    too_large = "O lote excede o limite de upload."
    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and int(content_length) > limit:
        raise HTTPException(413, too_large)
    invalid = f"Envie de 1 a {MAX_FILES} PDFs e selecione um tipo de documento válido."
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(422, invalid)

    async def limited_body():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit:
                raise HTTPException(413, too_large)
            yield chunk

    with pdf_upload_lock(project):
        await run_in_threadpool(check_pdf_queue, project, user)
        parser = MultiPartParser(request.headers, limited_body(), max_files=MAX_FILES, max_fields=1, max_part_size=1024)
        try:
            form = await parser.parse()
        except MultiPartException:
            raise HTTPException(400, invalid) from None
        try:
            files = form.getlist("files")
            kind = form.get("kind", "article")
            if kind not in ("article", "thesis") or not files or not all(isinstance(file, UploadFile) for file in files):
                raise HTTPException(422, invalid)
            return {"documents": await run_in_threadpool(save_uploads, project, user, files, kind)}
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


def check_pdf_queue(project, user):
    with db() as conn:
        project_for(conn, project, user)
        if conn.execute("""SELECT 1 FROM documents WHERE project=? AND format='pdf'
                           AND status IN ('queued','running') LIMIT 1""", (project,)).fetchone():
            raise HTTPException(409, PDF_BATCH_BUSY)


def save_uploads(project, user, files, kind):
    results = []
    for uploaded in files:
        name = Path(uploaded.filename or "documento.pdf").name[:180]
        content = uploaded.file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD or not content.startswith(b"%PDF-"):
            results.append({"name": name, "error": "Arquivo acima do limite ou com assinatura PDF inválida."})
            continue
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project_for(conn, project, user)
            results.append(save(conn, project, kind, "pdf", name, content))
    return results


@app.post("/projects/{project}/text", status_code=202)
def add_text(project: str, request: AuditableText, user: User):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        project_for(conn, project, user)
        return save(conn, project, "thesis", "txt", request.name, request.text.encode())


@app.patch("/documents/{document}/metadata")
def update_metadata(document: str, request: Metadata, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
        if record["status"] != "ready":
            raise HTTPException(409, "A extração ainda não está disponível.")
        merged = {**json.loads(record["metadata"]), **request.model_dump()}
        conn.execute("UPDATE documents SET metadata=? WHERE id=?", (dump(merged), document))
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


@app.post("/documents/{document}/reprocess", status_code=202)
def reprocess(document: str, user: User):
    with db() as conn:
        record = document_for(conn, document, user)
        if record["status"] != "failed":
            raise HTTPException(409, "Apenas extrações com falha podem ser reenviadas.")
        conn.execute("UPDATE documents SET status='queued',error=NULL WHERE id=? AND status='failed'", (document,))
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

    calibration = configured_calibration()
    active = calibration if request.profile_confirmed else None
    results = []
    for page in pages:
        if page["review"]:
            results.append({"page": page["number"], "start": None, "end": None, "excerpt": "", "words": 0,
                            "sentences": 0, "score": None, "estimate": None, "signals": [], "reason": "extracao_em_revisao"})
            continue
        segments = list(windows(page["text"])) or [(0, 0, "")]
        for start, end, excerpt in segments:
            entry = inspect_excerpt(excerpt, active)
            if entry["reason"] == "sem_calibracao" and calibration:
                entry["reason"] = "perfil_nao_confirmado"
            results.append({"page": page["number"], "start": start, "end": end, "excerpt": excerpt, **entry})
    return {"version": STYLE_VERSION, "minimum_words": MIN_WORDS, "minimum_sentences": MIN_SENTENCES,
            "calibration": {"corpus": calibration["corpus"], **calibration["validation"]} if calibration else None,
            "results": results}


@app.get("/projects/{project}/audits")
def audits(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return [summary(dict(row)) for row in conn.execute(
            "SELECT * FROM audits WHERE project=? ORDER BY created DESC,rowid DESC", (project,)
        )]


def summary(run):
    return {**{key: run[key] for key in ("id", "document", "model", "prompt", "status", "next_part", "total", "error", "created")},
            "scope": json.loads(run["scope"]), "corpus_size": len(json.loads(run["corpus"]))}


def scope_plan(conn, project, user, scope):
    own = project_for(conn, project, user)
    thesis = document_for(conn, scope.document, user)
    if thesis["project"] != project or thesis["kind"] != "thesis" or thesis["status"] != "ready":
        raise HTTPException(422, "Selecione uma tese deste projeto com extração concluída.")
    fields = scope.model_dump(exclude={"bibliography"})
    pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (scope.document,)).fetchall()
    parts, extracted = split_thesis(pages, fields)
    if not parts:
        raise HTTPException(422, "Nenhum trecho extraível no escopo informado.")
    structured = conn.execute("SELECT text FROM bibliographies WHERE document=?", (scope.document,)).fetchone()
    bibliography = "\n".join(filter(None, (scope.bibliography, structured[0] if structured else "", extracted))).strip()
    return own, fields, parts, bibliography


def corpus_for(conn, project, thesis):
    return [doc_json(row) for row in conn.execute(
        """SELECT id,sha,metadata FROM documents WHERE project=? AND kind='article' AND status='ready'
           AND sha <> (SELECT sha FROM documents WHERE id=?) ORDER BY id""",
        (project, thesis),
    )]


@app.post("/projects/{project}/audits/preview")
def preview_audit(project: str, scope: Scope, user: User):
    with db() as conn:
        own, _, parts, bibliography = scope_plan(conn, project, user, scope)
        corpus = corpus_for(conn, project, scope.document)
    return {"parts": len(parts), "pages": len({part["page"] for part in parts}),
            "review_pages": sorted({part["page"] for part in parts if part["review"]}),
            "corpus_size": len(corpus), "has_references": bool(bibliography),
            "citation_check": citation_preview(parts, bibliography, corpus),
            "consent": bool(own["consent"]), "model": model()}


@app.post("/projects/{project}/audits", status_code=202)
def queue(project: str, scope: Scope, user: User,
          idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        own = project_for(conn, project, user)
        fingerprint = digest(scope.model_dump())
        if idempotency_key:
            previous = conn.execute("""SELECT r.fingerprint,r.audit,a.status FROM audit_requests r
                                      JOIN audits a ON a.id=r.audit WHERE r.project=? AND r.key=?""",
                                    (project, idempotency_key)).fetchone()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise HTTPException(409, "A chave de criação já foi utilizada com outro escopo.")
                return {"id": previous["audit"], "status": previous["status"]}
        if not own["consent"]:
            raise HTTPException(409, "Autorize o envio de trechos antes de iniciar a auditoria.")
        _, fields, parts, bibliography = scope_plan(conn, project, user, scope)
        if not bibliography and not scope.context.strip():
            raise HTTPException(422, "Informe as referências bibliográficas ou descreva o contexto do trecho.")
        corpus = corpus_for(conn, project, scope.document)
        run = identifier()
        conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,total)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                     (run, project, scope.document, dump(fields), dump(corpus), bibliography,
                      model(), PROMPT_VERSION, len(parts)))
        conn.executemany("INSERT INTO audit_parts(audit,part,payload) VALUES (?,?,?)",
                         [(run, index, dump(part)) for index, part in enumerate(parts)])
        if model() and os.environ.get("LLM_BASE_URL"):
            conn.execute("INSERT INTO audit_inference VALUES (?,?)", (run, digest(inference_identity())))
        if idempotency_key:
            conn.execute("INSERT INTO audit_requests VALUES (?,?,?,?)", (project, idempotency_key, fingerprint, run))
        return {"id": run, "status": "queued"}


@app.get("/audits/{audit}")
def audit_status(audit: str, user: User):
    with db() as conn:
        return summary(audit_for(conn, audit, user))


@app.post("/audits/{audit}/{action}", status_code=202)
def control(audit: str, user: User, action: Literal["cancel", "resume"]):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = audit_for(conn, audit, user)
        if action == "cancel" and run["status"] in {"running", "queued", "paused"}:
            changed = "cancelled"
        elif action == "resume" and run["status"] in {"paused", "failed", "cancelled"}:
            changed = "queued"
        else:
            raise HTTPException(409, "A ação não é válida no estado atual.")
        conn.execute("UPDATE audits SET status=?,error=NULL,updated=CURRENT_TIMESTAMP WHERE id=?", (changed, audit))
    return {"status": changed}


def report(conn, run):
    results = []
    for row in conn.execute("SELECT payload,review FROM results WHERE audit=? ORDER BY part,claim_id", (run["id"],)):
        result = json.loads(row["payload"])
        result["review"] = json.loads(row["review"]) if row["review"] else None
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
                              count(CASE WHEN status IN ('pending','unknown') THEN 1 END) unconfirmed_calls
                              FROM usage WHERE project=? AND run=?""",
                              (run["project"], run["id"])).fetchone())
    return {**summary(run), "metrics": metrics(results), "pending_review": sum(
        r["needs_review"] and not r["review"] for r in results
    ), "pages_processed": pages_processed, "pages_in_scope": pages_in_scope,
        "results": results, "usage": usage,
        "reviewed_metrics": metrics([{"verdict": r["review"]["verdict"]} for r in results if r["review"]])}


@app.get("/audits/{audit}/results")
def results(audit: str, user: User):
    with db() as conn:
        conn.execute("BEGIN")
        return report(conn, audit_for(conn, audit, user))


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
            match = conn.execute("""SELECT d.name,p.text,p.printed,p.review FROM pages p
                                    JOIN documents d ON d.id=p.document WHERE d.project=? AND d.id=?
                                    AND d.kind='article' AND d.status='ready' AND p.number=?""",
                                 (run["project"], evidence.document, evidence.page)).fetchone()
            if not match or evidence.quote not in match["text"]:
                raise HTTPException(422, "O trecho literal não foi encontrado nessa página de um artigo do projeto.")
            start = match["text"].index(evidence.quote)
            verified = {**evidence.model_dump(), "name": match["name"], "printed": match["printed"],
                        "start": start, "end": start + len(evidence.quote), "review_required": bool(match["review"])}
        if request.verdict != "indeterminada" and not (verified or json.loads(record[0])["evidence"]):
            raise HTTPException(422, "Uma classificação conclusiva exige evidência registrada.")
        reviewed = {"verdict": request.verdict, "note": request.note, "evidence": verified,
                    "reviewer": user, "reviewed_at": datetime.now(UTC).isoformat()}
        conn.execute("UPDATE results SET review=? WHERE audit=? AND claim_id=?", (dump(reviewed), audit, claim))
    return reviewed


@app.get("/audits/{audit}/export/{format}")
def export(audit: str, format: Literal["csv", "json"], user: User):
    with db() as conn:
        conn.execute("BEGIN")
        data = report(conn, audit_for(conn, audit, user))
    headers = {"Content-Disposition": f'attachment; filename="thesys-{audit}.{format}"'}
    if format == "json":
        return JSONResponse(data, headers=headers)
    out = io.StringIO()
    writer = csv.writer(out)
    fields = ("claim", "citation", "verdict", "rationale", "location", "evidence", "recommendation", "review")
    writer.writerow(fields)
    for row in data["results"]:
        values = [value if isinstance(value := row[key], str) else dump(value) for key in fields]
        writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value for value in values])
    return Response(out.getvalue(), media_type="text/csv", headers=headers)


@app.get("/projects/{project}/chat")
def history(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        rows = conn.execute("SELECT * FROM chat WHERE project=? ORDER BY id DESC LIMIT 100", (project,)).fetchall()
        return [{"question": row["question"], "response": json.loads(row["response"])} for row in reversed(rows)]


@app.post("/projects/{project}/chat")
def chat(project: str, request: ChatRequest, user: User, accept: Annotated[str, Header()] = ""):
    with db() as conn:
        owned = project_for(conn, project, user)
        docs = [row[0] for row in conn.execute(
            "SELECT id FROM documents WHERE project=? AND kind='article' AND status='ready'", (project,)
        )]

    def answer():
        response = {"text": "Evidência insuficiente. Informe a referência ou importe o artigo.", "evidence": []}
        local_evidence = []
        try:
            rows = [row for row in retrieve(project, request.question, docs, limit=5, allow_lexical_fallback=True)
                    if not row["review"] and len(row["text"]) >= 15]
            local_evidence = literal_evidence([
                Quote(chunk_id=row["id"], quote=row["text"][:350]) for row in rows
            ], rows) or []
            if rows and owned["consent"] and model():
                aliases = {str(i): {**row, "text": row["text"][:1900]} for i, row in enumerate(rows, 1)}
                sent = [{"chunk_id": alias, "text": row["text"]} for alias, row in aliases.items()]
                schema = object_schema(text=STRING, evidence=array(object_schema(
                    chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING
                )))
                payload = {"question": request.question, "language": request.language, "excerpts": sent}
                key, cached = cached_response(project, "chat", PROMPT_VERSION, [payload, aliases])
                chat_id = identifier()
                for _ in range(2):
                    raw = cached if cached is not None else call(
                               project, chat_id, "chat", "Responda no idioma solicitado, apenas com evidência "
                               "recuperada e citações literais. Sem suporte, declare evidência insuficiente. "
                               "Não calcule indicadores globais.", payload, schema)
                    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str) or not raw["text"].strip():
                        continue
                    try:
                        quotes = [Quote.model_validate(item) for item in raw.get("evidence", [])]
                    except (ValueError, TypeError):
                        continue
                    evidence = literal_evidence([
                        Quote(chunk_id=aliases.get(quote.chunk_id, {}).get("id", ""), quote=quote.quote) for quote in quotes
                    ], list(aliases.values()))
                    if evidence:
                        response = {"text": raw["text"], "evidence": evidence}
                        if cached is None:
                            save_response(project, key, raw)
                        break
            elif rows:
                response = {"text": "Encontrei trechos para conferência. A avaliação com IA requer consentimento e modelo configurado.",
                            "evidence": local_evidence}
        except Paused as reason:
            response = {"text": str(reason), "evidence": local_evidence}
        except Exception:
            response["text"] = "A recuperação está indisponível. Tente novamente após verificar os serviços."
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM projects WHERE id=? AND owner=?", (project, user)).fetchone():
                conn.execute("INSERT INTO chat(project,question,response) VALUES (?,?,?)",
                             (project, request.question, dump(response)))
        return response

    if accept.strip().lower() == "application/json":
        return answer()

    def events():
        yield "data: " + dump({"type": "progress"}) + "\n\n"
        yield "data: " + dump({"type": "answer", **answer()}) + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

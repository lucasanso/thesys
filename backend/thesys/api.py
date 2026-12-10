import csv
import hashlib
import hmac
import io
import json
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from .audit import CLASSES, Quote, literal_evidence, metrics, split_thesis
from .db import db, dump, identifier, initialize, original
from .llm import PROMPT_VERSION, STRING, Paused, array, call, model, object_schema
from .retrieval import clear_vectors, retrieve

MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "25")) * 1024 * 1024
MAX_FILES = 10


@asynccontextmanager
async def lifespan(_):
    initialize()
    yield


app = FastAPI(title="Thesys", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
bearer = HTTPBearer(auto_error=False)


def auth(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    tokens = json.loads(os.environ.get("THESYS_USERS", "{}"))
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
    name: str = Field(min_length=1, max_length=100)


class Consent(BaseModel):
    consent: bool


class AuditableText(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=300_000)


class Metadata(BaseModel):
    title: str = Field(min_length=1, max_length=350)
    authors: str = Field(default="", max_length=350)
    year: int | None = Field(default=None, ge=1000, le=2200)
    doi: str | None = Field(default=None, pattern=r"^10\.\d{4,9}/\S+$", max_length=200)


class Scope(BaseModel):
    document: str
    first: int = Field(default=1, ge=1, le=1500)
    last: int = Field(default=1500, ge=1, le=1500)
    paragraph_first: int = Field(default=1, ge=1)
    paragraph_last: int = Field(default=50000, ge=1)
    chapter: str = Field(default="", max_length=120)
    bibliography: str = Field(default="", max_length=280_000)
    context: str = Field(default="", max_length=800)

    @model_validator(mode="after")
    def ordered(self):
        if self.first > self.last or self.paragraph_first > self.paragraph_last:
            raise ValueError("Informe um intervalo em ordem crescente.")
        return self


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    language: str = Field(default="português", min_length=2, max_length=40)


class Review(BaseModel):
    verdict: Literal["sustentada", "parcial", "contraditória", "não sustentada", "indeterminada"]
    note: str = Field(min_length=1, max_length=1000)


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
            "SELECT * FROM documents WHERE project=? ORDER BY created DESC", (project,)
        )]


def save(conn, project, kind, format, name, content):
    sha = hashlib.sha256(content).hexdigest()
    existing = conn.execute("SELECT * FROM documents WHERE project=? AND kind=? AND sha=?",
                            (project, kind, sha)).fetchone()
    if existing:
        return {**doc_json(existing), "duplicate": True}
    doc = identifier()
    destination = original(project, doc, format)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with destination.open("xb") as stream:
        stream.write(content)
    destination.chmod(0o600)
    try:
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha) VALUES (?,?,?,?,?,?)",
                     (doc, project, kind, format, name, sha))
    except Exception:
        destination.unlink()
        raise
    return doc_json(conn.execute("SELECT * FROM documents WHERE id=?", (doc,)).fetchone())


@app.post("/projects/{project}/documents", status_code=202)
def upload(project: str, user: User, files: Annotated[list[UploadFile], File()],
           kind: Annotated[Literal["article", "thesis"], Form()] = "article"):
    with db() as conn:
        project_for(conn, project, user)
    if not 1 <= len(files) <= MAX_FILES:
        raise HTTPException(422, "Envie até 10 PDFs por lote.")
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
    return {"documents": results}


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


@app.get("/projects/{project}/audits")
def audits(project: str, user: User):
    with db() as conn:
        project_for(conn, project, user)
        return [summary(dict(row)) for row in conn.execute(
            "SELECT * FROM audits WHERE project=? ORDER BY created DESC,id", (project,)
        )]


def summary(run):
    return {**{key: run[key] for key in ("id", "document", "model", "prompt", "status", "next_part", "total", "error", "created")},
            "scope": json.loads(run["scope"]), "corpus_size": len(json.loads(run["corpus"]))}


@app.post("/projects/{project}/audits", status_code=202)
def queue(project: str, scope: Scope, user: User):
    with db() as conn:
        own = project_for(conn, project, user)
        if not own["consent"]:
            raise HTTPException(409, "Autorize o envio de trechos antes de iniciar a auditoria.")
        thesis = document_for(conn, scope.document, user)
        if thesis["project"] != project or thesis["kind"] != "thesis" or thesis["status"] != "ready":
            raise HTTPException(422, "Selecione uma tese deste projeto com extração concluída.")
        fields = scope.model_dump(exclude={"bibliography"})
        pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (scope.document,)).fetchall()
        parts, extracted_bibliography = split_thesis(pages, fields)
        structured = conn.execute("SELECT text FROM bibliographies WHERE document=?", (scope.document,)).fetchone()
        supplied = "\n".join(filter(None, (scope.bibliography, structured[0] if structured else "")))
        if not parts:
            raise HTTPException(422, "Nenhum trecho extraível no escopo informado.")
        if not supplied.strip() and not extracted_bibliography.strip() and not scope.context.strip():
            raise HTTPException(422, "Informe as referências bibliográficas ou descreva o contexto do trecho.")
        corpus = [doc_json(row) for row in conn.execute(
            "SELECT id,sha,metadata FROM documents WHERE project=? AND kind='article' AND status='ready' ORDER BY id",
            (project,)
        )]
        run = identifier()
        conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,total)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                     (run, project, scope.document, dump(fields), dump(corpus), supplied,
                      model(), PROMPT_VERSION, len(parts)))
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
    pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (run["document"],)).fetchall()
    parts, _ = split_thesis(pages, json.loads(run["scope"]))
    processed = {part["page"] for part in parts[:run["next_part"]]}
    unfinished = {part["page"] for part in parts[run["next_part"]:]}
    usage = dict(conn.execute("""SELECT coalesce(sum(input),0) input,coalesce(sum(output),0) output,
                              coalesce(sum(cost),0.0) cost_usd FROM usage WHERE project=? AND run=?""",
                              (run["project"], run["id"])).fetchone())
    return {**summary(run), "metrics": metrics(results), "pending_review": sum(
        r["needs_review"] and not r["review"] for r in results
    ), "pages_processed": len(processed - unfinished), "pages_in_scope": len({part["page"] for part in parts}),
        "results": results, "usage": usage,
        "reviewed_metrics": metrics([{"verdict": r["review"]["verdict"]} for r in results if r["review"]])}


@app.get("/audits/{audit}/results")
def results(audit: str, user: User):
    with db() as conn:
        return report(conn, audit_for(conn, audit, user))


@app.put("/audits/{audit}/results/{claim}/review")
def review(audit: str, claim: str, request: Review, user: User):
    with db() as conn:
        audit_for(conn, audit, user)
        record = conn.execute("SELECT payload FROM results WHERE audit=? AND claim_id=?", (audit, claim)).fetchone()
        if not record:
            raise HTTPException(404, "Afirmação não encontrada.")
        if request.verdict != "indeterminada" and not json.loads(record[0])["evidence"]:
            raise HTTPException(422, "Uma classificação conclusiva exige evidência registrada.")
        reviewed = {**request.model_dump(), "reviewer": user}
        conn.execute("UPDATE results SET review=? WHERE audit=? AND claim_id=?", (dump(reviewed), audit, claim))
    return reviewed


@app.get("/audits/{audit}/export/{format}")
def export(audit: str, format: Literal["csv", "json"], user: User):
    with db() as conn:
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
def chat(project: str, request: ChatRequest, user: User):
    with db() as conn:
        owned = project_for(conn, project, user)
        docs = [row[0] for row in conn.execute(
            "SELECT id FROM documents WHERE project=? AND kind='article' AND status='ready'", (project,)
        )]

    def events():
        yield "data: " + dump({"type": "progress"}) + "\n\n"
        response = {"text": "Evidência insuficiente. Informe a referência ou importe o artigo.", "evidence": []}
        try:
            rows = retrieve(project, request.question, docs, limit=5)
            if rows and owned["consent"] and model():
                sent = [{"chunk_id": row["id"], "text": row["text"][:1900]} for row in rows if not row["review"]]
                available = [row for row in rows if not row["review"]]
                schema = object_schema(text=STRING, evidence=array(object_schema(chunk_id=STRING, quote=STRING)))
                for _ in range(2):
                    raw = call(project, identifier(), "chat", "Responda no idioma solicitado, apenas com evidência "
                               "recuperada e citações literais. Sem suporte, declare evidência insuficiente. "
                               "Não calcule indicadores globais.", {"question": request.question,
                               "language": request.language, "excerpts": sent}, schema)
                    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
                        continue
                    try:
                        quotes = [Quote.model_validate(item) for item in raw.get("evidence", [])]
                    except (ValueError, TypeError):
                        continue
                    evidence = literal_evidence(quotes, available)
                    if evidence:
                        response = {"text": raw["text"], "evidence": evidence}
                        break
            elif rows:
                response = {"text": "Encontrei trechos para conferência. A avaliação com IA requer consentimento e modelo configurado.",
                            "evidence": literal_evidence([
                                Quote(chunk_id=row["id"], quote=row["text"][:350]) for row in rows
                                if not row["review"] and len(row["text"]) >= 15
                            ], rows) or []}
        except Paused as reason:
            response["text"] = str(reason)
        except Exception:
            response["text"] = "A recuperação está indisponível. Tente novamente após verificar os serviços."
        with db() as conn:
            if conn.execute("SELECT 1 FROM projects WHERE id=? AND owner=?", (project, user)).fetchone():
                conn.execute("INSERT INTO chat(project,question,response) VALUES (?,?,?)",
                             (project, request.question, dump(response)))
        yield "data: " + dump({"type": "answer", **response}) + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

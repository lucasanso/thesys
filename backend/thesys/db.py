import fcntl
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .language import identify_language
from uuid import uuid4

DATA = Path(os.environ.get("THESYS_DATA", "data")).resolve()
CHAT_RETENTION = "-30 days"


def identifier():
    return str(uuid4())


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def document_pages(conn, document):
    return [{**dict(row), "features": json.loads(row["features"] or "{}")} for row in conn.execute("""
        SELECT p.*, f.payload AS features FROM pages p LEFT JOIN page_features f
        ON (f.document,f.number)=(p.document,p.number) WHERE p.document=? ORDER BY p.number
    """, (document,))]


def create_chat_session(conn, project):
    session = identifier()
    conn.execute("INSERT INTO chat_sessions(id,project) VALUES (?,?)", (session, project))
    return session


def purge_expired_chats():
    with db() as conn:
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM chat_sessions WHERE archived_at <= datetime('now', ?) LIMIT 1",
                            (CHAT_RETENTION,)).fetchone():
            return 0
        conn.execute("""INSERT OR IGNORE INTO expired_chat_sources(document,project,format)
                        SELECT d.id,d.project,d.format FROM documents d JOIN chat_sessions s ON s.id=d.chat_session
                        WHERE s.archived_at <= datetime('now', ?)""", (CHAT_RETENTION,))
        conn.execute("""DELETE FROM lexical WHERE id IN (SELECT c.id FROM chunks c JOIN documents d ON d.id=c.document
                        JOIN chat_sessions s ON s.id=d.chat_session WHERE s.archived_at <= datetime('now', ?))""",
                     (CHAT_RETENTION,))
        removed = conn.execute("DELETE FROM chat_sessions WHERE archived_at <= datetime('now', ?)",
                               (CHAT_RETENTION,)).rowcount
        if removed:
            conn.commit()
            conn.execute("PRAGMA busy_timeout=0")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed


@contextmanager
def chat_source_lock(*, blocking=True):
    with (DATA / "chat-sources.lock").open("ab") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


@contextmanager
def db():
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(DATA / "thesys.sqlite", timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize():
    with db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
            consent INTEGER NOT NULL DEFAULT 0, created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            kind TEXT NOT NULL, format TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', metadata TEXT NOT NULL DEFAULT '{}', error TEXT,
            created TEXT DEFAULT CURRENT_TIMESTAMP, chat_session TEXT REFERENCES chat_sessions ON DELETE CASCADE,
            chat_consumed INTEGER NOT NULL DEFAULT 0,
            UNIQUE(project, kind, sha)
        );
        CREATE TABLE IF NOT EXISTS pages (
            document TEXT NOT NULL REFERENCES documents ON DELETE CASCADE, number INTEGER NOT NULL,
            text TEXT NOT NULL, printed TEXT, review INTEGER NOT NULL, PRIMARY KEY(document, number)
        );
        CREATE TABLE IF NOT EXISTS page_features (
            document TEXT NOT NULL, number INTEGER NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(document, number), FOREIGN KEY(document, number) REFERENCES pages ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS bibliographies (
            document TEXT PRIMARY KEY REFERENCES documents ON DELETE CASCADE,
            text TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS citation_choices (
            thesis TEXT REFERENCES documents ON DELETE CASCADE,
            marker TEXT NOT NULL,
            article TEXT NOT NULL REFERENCES documents ON DELETE CASCADE,
            PRIMARY KEY(thesis, marker)
        );
        CREATE TABLE IF NOT EXISTS provider_checks (
            project TEXT REFERENCES projects ON DELETE CASCADE,
            fingerprint TEXT NOT NULL,
            status TEXT NOT NULL, detail TEXT NOT NULL, checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(project, fingerprint)
        );
        CREATE TABLE IF NOT EXISTS thesis_sections (
            document TEXT PRIMARY KEY REFERENCES documents ON DELETE CASCADE,
            sections TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS upload_batches (
            project TEXT PRIMARY KEY REFERENCES projects ON DELETE CASCADE,
            id TEXT NOT NULL UNIQUE, expected INTEGER NOT NULL, received INTEGER NOT NULL DEFAULT 0,
            expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS upload_batch_parts (
            batch TEXT NOT NULL REFERENCES upload_batches(id) ON DELETE CASCADE,
            key TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(batch,key)
        );
        CREATE TABLE IF NOT EXISTS chunks (
            id TEXT PRIMARY KEY, document TEXT NOT NULL REFERENCES documents ON DELETE CASCADE,
            page INTEGER NOT NULL, section TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
            text TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document);
        CREATE VIRTUAL TABLE IF NOT EXISTS lexical USING fts5(
            id UNINDEXED, project UNINDEXED, text, tokenize='unicode61 remove_diacritics 2'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS article_summaries USING fts5(
            document UNINDEXED, project UNINDEXED, text, tokenize='unicode61 remove_diacritics 2'
        );
        CREATE TABLE IF NOT EXISTS audits (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            document TEXT NOT NULL REFERENCES documents ON DELETE CASCADE, scope TEXT NOT NULL,
            corpus TEXT NOT NULL, bibliography TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', next_part INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL DEFAULT 0, error TEXT, error_code TEXT,
            created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS results (
            audit TEXT NOT NULL REFERENCES audits ON DELETE CASCADE, claim_id TEXT NOT NULL,
            part INTEGER NOT NULL, payload TEXT NOT NULL, review TEXT,
            PRIMARY KEY(audit, claim_id)
        );
        CREATE TABLE IF NOT EXISTS audit_parts (
            audit TEXT NOT NULL REFERENCES audits ON DELETE CASCADE,
            part INTEGER NOT NULL, payload TEXT NOT NULL, drafts TEXT,
            PRIMARY KEY(audit, part)
        );
        CREATE TABLE IF NOT EXISTS project_institutions (
            project TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
            aliases TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS claim_steps (
            audit TEXT NOT NULL REFERENCES audits ON DELETE CASCADE,
            claim_id TEXT NOT NULL, step TEXT NOT NULL, key TEXT NOT NULL,
            status TEXT NOT NULL, payload TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            updated REAL NOT NULL, not_before REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(audit,claim_id,step,key)
        );
        CREATE INDEX IF NOT EXISTS claim_steps_due ON claim_steps(audit,status,not_before);
        CREATE TABLE IF NOT EXISTS audit_activity (
            audit TEXT PRIMARY KEY REFERENCES audits ON DELETE CASCADE,
            status TEXT NOT NULL, since REAL NOT NULL, active REAL NOT NULL DEFAULT 0,
            paused REAL NOT NULL DEFAULT 0, stage TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS provider_breakers (
            fingerprint TEXT PRIMARY KEY, failures INTEGER NOT NULL, first_failure REAL NOT NULL,
            opened REAL, probe_at REAL, detail TEXT NOT NULL, permanent INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS inference_cache (
            key TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            payload TEXT NOT NULL, created REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS inference_cache_age ON inference_cache(created);
        CREATE TABLE IF NOT EXISTS job_heartbeats (
            lane TEXT NOT NULL, job TEXT NOT NULL, seen REAL NOT NULL, PRIMARY KEY(lane,job)
        );
        CREATE TABLE IF NOT EXISTS audit_bibliography (
            audit TEXT PRIMARY KEY REFERENCES audits ON DELETE CASCADE, entries TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_feedback (
            audit TEXT NOT NULL, claim_id TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(audit, claim_id),
            FOREIGN KEY(audit, claim_id) REFERENCES results(audit, claim_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS audit_pilot (
            audit TEXT PRIMARY KEY REFERENCES audits ON DELETE CASCADE, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_requests (
            project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            key TEXT NOT NULL, fingerprint TEXT NOT NULL,
            audit TEXT NOT NULL REFERENCES audits ON DELETE CASCADE,
            PRIMARY KEY(project, key)
        );
        CREATE TABLE IF NOT EXISTS audit_inference (
            audit TEXT PRIMARY KEY REFERENCES audits ON DELETE CASCADE,
            fingerprint TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, archived_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS chat_one_active ON chat_sessions(project) WHERE archived_at IS NULL;
        CREATE INDEX IF NOT EXISTS chat_archive_expiry ON chat_sessions(archived_at, project);
        CREATE TABLE IF NOT EXISTS expired_chat_sources (
            document TEXT PRIMARY KEY, project TEXT NOT NULL, format TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chat (
            id INTEGER PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            question TEXT NOT NULL, response TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP,
            session TEXT NOT NULL REFERENCES chat_sessions ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS chat_jobs (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            session TEXT NOT NULL REFERENCES chat_sessions ON DELETE CASCADE,
            request_key TEXT NOT NULL, payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', error TEXT,
            turn INTEGER REFERENCES chat ON DELETE CASCADE, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(session, request_key)
        );
        CREATE INDEX IF NOT EXISTS chat_jobs_queue ON chat_jobs(status, created);
        CREATE TABLE IF NOT EXISTS cache (
            key TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            payload TEXT NOT NULL, chat_session TEXT REFERENCES chat_sessions ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS usage (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            run TEXT NOT NULL, model TEXT NOT NULL, provider TEXT NOT NULL,
            input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0,
            cost REAL NOT NULL DEFAULT 0, reserved REAL NOT NULL,
            status TEXT NOT NULL, latency INTEGER, step TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS retired_spend (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), cost REAL NOT NULL
        );
        INSERT OR IGNORE INTO retired_spend VALUES (1,0);
        CREATE INDEX IF NOT EXISTS documents_queue ON documents(status, created);
        CREATE INDEX IF NOT EXISTS audits_queue ON audits(status, created);
        CREATE INDEX IF NOT EXISTS usage_run ON usage(project, run);
        """)
        conn.execute("BEGIN IMMEDIATE")
        if "error_code" not in {row["name"] for row in conn.execute("PRAGMA table_info(audits)")}:
            conn.execute("ALTER TABLE audits ADD COLUMN error_code TEXT")
        if "step" not in {row["name"] for row in conn.execute("PRAGMA table_info(usage)")}:
            conn.execute("ALTER TABLE usage ADD COLUMN step TEXT")
        document_columns = {row["name"] for row in conn.execute("PRAGMA table_info(documents)")}
        if "chat_session" not in document_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN chat_session TEXT REFERENCES chat_sessions ON DELETE CASCADE")
        if "session" not in {row["name"] for row in conn.execute("PRAGMA table_info(chat)")}:
            conn.execute("ALTER TABLE chat ADD COLUMN session TEXT REFERENCES chat_sessions ON DELETE CASCADE")
        if "chat_consumed" not in document_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN chat_consumed INTEGER NOT NULL DEFAULT 0")
            conn.execute("""UPDATE documents AS d SET chat_consumed=1
                WHERE d.chat_session IS NOT NULL AND d.format='txt' AND (
                    EXISTS(SELECT 1 FROM chat_jobs j, json_each(j.payload,'$.documents') doc
                           WHERE j.session=d.chat_session AND doc.value=d.id)
                    OR EXISTS(SELECT 1 FROM chat c, json_each(c.response,'$.evidence') evidence
                              WHERE c.session=d.chat_session AND json_extract(evidence.value,'$.document')=d.id)
                )""")
        if "chat_session" not in {row["name"] for row in conn.execute("PRAGMA table_info(cache)")}:
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("ALTER TABLE cache ADD COLUMN chat_session TEXT REFERENCES chat_sessions ON DELETE CASCADE")
            # The legacy chat response shape is distinct from cached audit drafts and judgments.
            conn.execute("""DELETE FROM cache WHERE json_type(payload,'$.text')='text'
                            AND json_type(payload,'$.evidence')='array' AND json_type(payload,'$.verdict') IS NULL""")
        conn.execute("""INSERT INTO chat_sessions(id,project,created)
                        SELECT lower(hex(randomblob(16))),p.id,coalesce((SELECT min(created) FROM chat WHERE project=p.id),
                                                                       CURRENT_TIMESTAMP)
                        FROM projects p WHERE NOT EXISTS
                        (SELECT 1 FROM chat_sessions s WHERE s.project=p.id AND s.archived_at IS NULL)""")
        conn.execute("""UPDATE chat SET session=(SELECT id FROM chat_sessions
                        WHERE project=chat.project AND archived_at IS NULL) WHERE session IS NULL""")
        conn.execute("CREATE INDEX IF NOT EXISTS chat_session_messages ON chat(session,id)")
        conn.execute("CREATE INDEX IF NOT EXISTS cache_chat_session ON cache(chat_session) WHERE chat_session IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS documents_chat_session ON documents(chat_session) WHERE chat_session IS NOT NULL")
        legacy = conn.execute("""SELECT d.id, (SELECT substr(p.text,1,12000) FROM pages p WHERE p.document=d.id
                               AND length(trim(p.text))>0 ORDER BY p.number LIMIT 1) sample FROM documents d
                               WHERE d.status='ready' AND json_type(d.metadata,'$.language') IS NULL""").fetchall()
        conn.executemany("UPDATE documents SET metadata=json_set(metadata,'$.language',?) WHERE id=?",
                         [(identify_language(row["sample"] or ""), row["id"]) for row in legacy])
    purge_expired_chats()


def original(project, document, format):
    return DATA / "documents" / project / f"{document}.{format}"

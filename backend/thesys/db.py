import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

DATA = Path(os.environ.get("THESYS_DATA", "data")).resolve()


def identifier():
    return str(uuid4())


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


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
            created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(project, kind, sha)
        );
        CREATE TABLE IF NOT EXISTS pages (
            document TEXT NOT NULL REFERENCES documents ON DELETE CASCADE, number INTEGER NOT NULL,
            text TEXT NOT NULL, printed TEXT, review INTEGER NOT NULL, PRIMARY KEY(document, number)
        );
        CREATE TABLE IF NOT EXISTS bibliographies (
            document TEXT PRIMARY KEY REFERENCES documents ON DELETE CASCADE,
            text TEXT NOT NULL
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
        CREATE TABLE IF NOT EXISTS audits (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            document TEXT NOT NULL REFERENCES documents ON DELETE CASCADE, scope TEXT NOT NULL,
            corpus TEXT NOT NULL, bibliography TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', next_part INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL DEFAULT 0, error TEXT,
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
        CREATE TABLE IF NOT EXISTS chat (
            id INTEGER PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            question TEXT NOT NULL, response TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS cache (
            key TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS usage (
            id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
            run TEXT NOT NULL, model TEXT NOT NULL, provider TEXT NOT NULL,
            input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0,
            cost REAL NOT NULL DEFAULT 0, reserved REAL NOT NULL,
            status TEXT NOT NULL, latency INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS retired_spend (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), cost REAL NOT NULL
        );
        INSERT OR IGNORE INTO retired_spend VALUES (1,0);
        CREATE INDEX IF NOT EXISTS documents_queue ON documents(status, created);
        CREATE INDEX IF NOT EXISTS audits_queue ON audits(status, created);
        CREATE INDEX IF NOT EXISTS usage_run ON usage(project, run);
        """)


def original(project, document, format):
    return DATA / "documents" / project / f"{document}.{format}"

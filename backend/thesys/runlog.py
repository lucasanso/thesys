"""Persistent execution log: one JSON object per line in THESYS_DATA/logs/thesys.jsonl.

Every record carries the job being processed (audit, document or chat job), so a report can gather all lines of
one analysis. The file rotates at 20 MB and keeps 5 old files."""
import json
import logging
import os
import traceback
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler

from .db import DATA

JOB = ContextVar("thesys_job", default=None)
LOGS = DATA / "logs"
FILE = LOGS / "thesys.jsonl"


class JsonLines(logging.Formatter):
    def format(self, record):
        job = JOB.get()
        entry = {"time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"), "level": record.levelname,
                 "logger": record.name, "message": record.getMessage(), "process": os.getpid()}
        if job:
            entry["job"], entry["table"] = job
        if record.exc_info:
            entry["traceback"] = "".join(traceback.format_exception(*record.exc_info))[-6000:]
        return json.dumps(entry, ensure_ascii=False)


def setup(level=logging.INFO):
    """Log to the console as before and, persistently, to the JSON lines file."""
    root = logging.getLogger()
    if any(getattr(handler, "thesys_persistent", False) for handler in root.handlers):
        return
    if not root.handlers:
        logging.basicConfig(level=level)
    root.setLevel(level)
    try:
        LOGS.mkdir(parents=True, exist_ok=True, mode=0o700)
        handler = RotatingFileHandler(FILE, maxBytes=20 * 1024 * 1024, backupCount=5, encoding="utf-8")
    except OSError as error:
        root.warning("Persistent log unavailable: %s", type(error).__name__)
        return
    handler.thesys_persistent = True
    handler.setFormatter(JsonLines())
    root.addHandler(handler)
    # The HTTP client logs every request at INFO: keep only its warnings.
    for name in ("httpx", "httpcore", "openai"):
        logging.getLogger(name).setLevel(logging.WARNING)


def entries(job=None, levels=None):
    """Read the log lines, oldest first, optionally of one job or mentioning it."""
    files = sorted(LOGS.glob("thesys.jsonl*"), key=lambda path: path.stat().st_mtime) if LOGS.exists() else []
    for path in files:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if job and entry.get("job") != job and job not in entry.get("message", ""):
                    continue
                if levels and entry.get("level") not in levels:
                    continue
                yield entry

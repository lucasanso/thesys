"""Durable checkpoints, timing of audit states, and recoverable work."""
import hashlib
import json
import os
import time
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar

from .db import db, dump

CLAIM = ContextVar("audit_checkpoint", default=None)
PROFILES = ("rapido", "padrao", "rigoroso")

def available_cpus():
    count = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            count = min(count, max(1, int(quota) // int(period)))
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return count


CPU_COUNT = available_cpus()


def env_int(name, default, low=1, high=1024):
    try:
        return max(low, min(high, int(os.environ.get(name, str(default)))))
    except ValueError:
        return default


def concurrency():
    return env_int("AUDIT_CONCURRENCY", min(8, max(2, CPU_COUNT)), high=32)


def onnx_threads():
    return env_int("ONNX_THREADS", max(1, CPU_COUNT // concurrency()))


@contextmanager
def claim_context(audit, claim, profile="padrao", *, project=None):
    token = CLAIM.set((audit, claim, profile, project))
    try:
        yield
    finally:
        CLAIM.reset(token)


def claim_profile():
    claim = CLAIM.get()
    return claim[2] if claim else "padrao"


def transition(conn, audit, status, stage=None):
    now = time.time()
    conn.execute("""
        INSERT INTO audit_activity(audit,status,since,stage) VALUES (?,?,?,?)
        ON CONFLICT(audit) DO UPDATE SET
            active=active+CASE WHEN audit_activity.status='running' THEN max(0,excluded.since-audit_activity.since) ELSE 0 END,
            paused=paused+CASE WHEN audit_activity.status IN ('paused','aguardando_provedor','retry_wait')
                               THEN max(0,excluded.since-audit_activity.since) ELSE 0 END,
            status=excluded.status,since=excluded.since,stage=excluded.stage
    """, (audit, status, now, stage or status))


def audit_progress(conn, audit, status):
    row = conn.execute("SELECT * FROM audit_activity WHERE audit=?", (audit,)).fetchone()
    processed = conn.execute("SELECT count(*) FROM results WHERE audit=?", (audit,)).fetchone()[0]
    totals = conn.execute("""SELECT coalesce(sum(json_array_length(drafts)),0), count(drafts), count(*)
                             FROM audit_parts WHERE audit=?""", (audit,)).fetchone()
    active = row["active"] if row else 0
    paused = row["paused"] if row else 0
    current_pause = 0.
    if row and row["status"] == status:
        elapsed = max(0, time.time() - row["since"])
        if status == "running":
            active += elapsed
        elif status in {"paused", "aguardando_provedor", "retry_wait"}:
            paused += elapsed
            current_pause = elapsed
    total = max(totals[0], processed)
    expected = total if totals[1] == totals[2] else round(total * totals[2] / totals[1]) if totals[1] else None
    if status in {"completed", "concluida_com_pendencias"}:
        expected = processed
    remaining = max(0, expected - processed) * active / processed if expected is not None and processed else None
    return {"stage": row["stage"] if row else status, "processed": processed, "total": expected,
            "total_estimated": expected is not None and totals[1] < totals[2] and status not in {"completed", "concluida_com_pendencias"},
            "remaining_seconds": remaining, "active_seconds": active, "paused_seconds": paused,
            "current_pause_seconds": current_pause}


def step(stage, identity, work, *, accept=lambda value: True):
    context = CLAIM.get()
    if context is None:
        return work()
    audit, claim, profile, _ = context
    key = hashlib.sha256(dump([profile, identity]).encode()).hexdigest()
    with db() as conn:
        previous = conn.execute("""SELECT payload FROM claim_steps
                                   WHERE audit=? AND claim_id=? AND step=? AND key=? AND status='completed'""",
                                (audit, claim, stage, key)).fetchone()
        if previous:
            return json.loads(previous[0])
        conn.execute("""INSERT INTO claim_steps(audit,claim_id,step,key,status,attempts,updated)
                        VALUES (?,?,?,?,'running',1,?) ON CONFLICT DO UPDATE SET
                        status='running',attempts=attempts+1,updated=excluded.updated""",
                     (audit, claim, stage, key, time.time()))
    value = work()
    if not accept(value):
        return value
    with db() as conn:
        conn.execute("""UPDATE claim_steps SET status='completed',payload=?,updated=?
                        WHERE audit=? AND claim_id=? AND step=? AND key=?""",
                     (dump(value), time.time(), audit, claim, stage, key))
    return value


def local_cache(model, items, compute):
    """Batch missing model inputs and persist only hashes and numeric outputs."""
    if not items:
        return []
    context = CLAIM.get()
    project = context[3] if context else None
    if project is None:
        return list(compute(items))
    keys = [hashlib.sha256(dump([project, model, item]).encode()).hexdigest() for item in items]
    with db() as conn:
        have = {row[0]: json.loads(row[1]) for row in conn.execute(
            "SELECT key,payload FROM inference_cache WHERE project=? AND key IN (SELECT value FROM json_each(?))", (project, dump(keys)))}
    missing = {key: item for key, item in zip(keys, items) if key not in have}
    if missing:
        scores = list(compute(list(missing.values())))
        if len(scores) != len(missing):
            raise ValueError("O modelo local devolveu um lote incompleto.")
        additions = dict(zip(missing, scores))
        with db() as conn:
            conn.executemany("INSERT OR IGNORE INTO inference_cache(key,project,payload,created) VALUES (?,?,?,?)",
                             [(key, project, dump(value), time.time()) for key, value in additions.items()])
        have.update(additions)
    return [have[key] for key in keys]


def save_terminal(conn, audit, claim, stage, status, payload, due=0):
    conn.execute("""INSERT INTO claim_steps(audit,claim_id,step,key,status,payload,attempts,updated,not_before)
                    VALUES (?,?,?,'',?,?,1,?,?) ON CONFLICT DO UPDATE SET
                    status=excluded.status,payload=excluded.payload,attempts=attempts+1,updated=excluded.updated,not_before=excluded.not_before""",
                 (audit, claim, stage, status, dump(payload), time.time(), due))

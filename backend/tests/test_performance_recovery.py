import json
import time
from types import SimpleNamespace

import httpx
import pytest
from openai import APIStatusError, APITimeoutError

from thesys import db, llm, provider_recovery, worker
from thesys.execution import claim_context, local_cache, step
from thesys.profile_audit import profile
from thesys.quality_gate import evaluate


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_PRICE_INPUT", "0")
    monkeypatch.setenv("LLM_PRICE_OUTPUT", "0")
    db.initialize()
    with db.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name,consent) VALUES ('a','test','Test',1),('b','test','Test',1)")
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha) VALUES ('target','a','thesis','txt','test','hash')")
        conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,status)
                        VALUES ('run','a','target','{}','[]','','test-model',?,'running')""", (llm.PROMPT_VERSION,))
    return "a"


def test_valid_paid_response_and_retrieval_survive_worker_recovery(project, monkeypatch):
    calls = []
    request = httpx.Request("POST", "https://example.test/v1/chat/completions")

    def complete(**options):
        payload = json.loads(options["messages"][-1]["content"])
        calls.append(payload["claim"])
        if calls == ["rate"]:
            raise APIStatusError("rate", response=httpx.Response(429, request=request, headers={"Retry-After": "15"}), body={})
        if calls[-1] == "timeout":
            raise APITimeoutError(request=request)
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=4, completion_tokens=4), choices=[
            SimpleNamespace(message=SimpleNamespace(content='{"query":"válida"}'))
        ])

    monkeypatch.setattr(llm, "OpenAI", lambda **options: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
    schema = llm.object_schema(query=llm.STRING)
    with claim_context("run", "c", project=project):
        assert step("evidencias_recuperadas", "index-1", lambda: ["first"]) == ["first"]
        with pytest.raises(llm.RetryLater) as rate:
            llm.call(project, "run", "query_translation", "traduza", {"claim": "rate"}, schema)
        assert rate.value.delay == 15
        assert llm.call(project, "run", "query_translation", "traduza", {"claim": "rate"}, schema) == {"query": "válida"}
        with pytest.raises(llm.RetryLater):
            llm.call(project, "run", "query_translation", "traduza", {"claim": "timeout"}, schema)
    worker.recover("audit", restart=True)
    with db.db() as conn:
        assert conn.execute("SELECT status FROM audits WHERE id='run'").fetchone()[0] == "queued"
        conn.execute("UPDATE audits SET status='running' WHERE id='run'")
    with claim_context("run", "c", project=project):
        assert step("evidencias_recuperadas", "index-1", lambda: pytest.fail("checkpoint perdido")) == ["first"]
        assert step("evidencias_recuperadas", "index-2", lambda: ["second"]) == ["second"]
        assert llm.call(project, "run", "query_translation", "traduza", {"claim": "rate"}, schema) == {"query": "válida"}
    assert calls == ["rate", "rate", "timeout"]


def test_breaker_opens_and_requeues_after_probe(project, monkeypatch):
    fingerprint = llm.provider_check_fingerprint()
    for expected in (False, False, True):
        assert provider_recovery.failure(fingerprint, "Falha temporária") is expected
    with db.db() as conn:
        conn.execute("UPDATE audits SET status='aguardando_provedor' WHERE id='run'")
        conn.execute("UPDATE provider_breakers SET probe_at=? WHERE fingerprint=?", (time.time() - 1, fingerprint))
    probes = []
    monkeypatch.setattr(worker, "check_provider", probes.append)
    worker.probe_provider()
    assert probes == [project] and provider_recovery.blocked(fingerprint) is None
    with db.db() as conn:
        assert conn.execute("SELECT status FROM audits WHERE id='run'").fetchone()[0] == "queued"


def test_invalid_literal_and_empty_rewrite_are_not_cacheable():
    schema = llm.object_schema(evidence=llm.array(llm.object_schema(chunk_id=llm.STRING, quote=llm.STRING)))
    payload = {"sources": [{"chunk_id": "1", "text": "A pesquisa acompanhou adultos."}]}
    assert llm.valid_cache_response({"evidence": [{"chunk_id": "1", "quote": "acompanhou adultos"}]}, schema, payload)
    assert not llm.valid_cache_response({"evidence": [{"chunk_id": "1", "quote": "acompanhou crianças"}]}, schema, payload)
    schema = llm.object_schema(claims=llm.array(llm.object_schema(claim=llm.STRING)))
    assert not llm.valid_cache_response({"claims": [{"claim": " "}]}, schema, {})


def test_local_cache_is_project_scoped(project):
    with claim_context("run", "x", project=project):
        assert local_cache("test", ["same"], lambda _: [1.]) == [1.]
        assert local_cache("test", ["same"], lambda _: pytest.fail("cache local perdido")) == [1.]
    with claim_context("run", "x", project="b"):
        assert local_cache("test", ["same"], lambda _: [2.]) == [2.]


def machine_factor():
    """How much slower this run is than the reference machine on the same pure-Python work (O-12).

    The throughput bound is a wall-clock time, so it is scaled by a reference workload measured in the same run;
    coverage or a slow CI runner then raises the bound instead of failing the test.
    """
    import time
    started = time.perf_counter()
    total = 0
    for value in range(300_000):
        total += value * value % 7
    return max(1., (time.perf_counter() - started) / REFERENCE_LOOP_SECONDS)


REFERENCE_LOOP_SECONDS = .03  # the loop above on the machine where 4.764 s was measured


def test_synthetic_audit_throughput(monkeypatch):
    monkeypatch.setenv("AUDIT_CONCURRENCY", "4")
    monkeypatch.setenv("LLM_CONCURRENCY", "4")
    factor = machine_factor()
    result = profile("ci", paragraphs=5, articles=188, latency=.08)
    assert result["claims"] == 40 and result["articles"] == 188
    assert result["active_seconds"] <= 2 * 4.764 * factor, (result["active_seconds"], factor)
    assert result["claim_p95_seconds"] <= 20 * factor


def test_quality_gate_rejects_missing_or_worse_required_evidence():
    modes = {"overall": {"sample": 20, "metrics": {
        name: {"value": 1.} for name in ("recall_at_8", "recall_at_20", "hit_at_3", "macro_f1", "contradiction_precision")
    }}}
    baseline = {"cited": modes, "unrestricted": modes, "citation": {"resolution_cases": 20, "resolution_accuracy": 1.}}
    assert evaluate(baseline, baseline)["passed"]
    assert not evaluate(baseline, {"cited": modes, "unrestricted": modes})["passed"]
    candidate = json.loads(json.dumps(baseline))
    candidate["unrestricted"]["overall"]["metrics"]["contradiction_precision"]["value"] = .999
    assert not evaluate(baseline, candidate)["passed"]

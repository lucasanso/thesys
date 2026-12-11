import json
import logging


def test_report_gathers_results_and_persistent_log(tmp_path, monkeypatch):
    from thesys import db as database, runlog, run_report
    monkeypatch.setattr(database, "DATA", tmp_path)
    monkeypatch.setattr(runlog, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(runlog, "FILE", tmp_path / "logs" / "thesys.jsonl")
    monkeypatch.setattr(run_report, "DATA", tmp_path)
    database.initialize()
    root = logging.getLogger()
    before = list(root.handlers)
    runlog.setup()
    try:
        with database.db() as conn:
            conn.execute("INSERT INTO projects(id,owner,name) VALUES('p','o','P')")
            conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status) VALUES('t','p','thesis','pdf','T','x','ready')")
            conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,status)
                            VALUES('a1','p','t','{}','[]','','m','p','completed')""")
            conn.execute("INSERT INTO results VALUES ('a1','c',0,?,NULL)", (json.dumps(
                {"verdict": "indeterminada", "reason_code": "sem_trechos_recuperados", "claim": "X", "rationale": "Y",
                 "location": {"page": 3}, "evidence": []}),))
        token = runlog.JOB.set(("a1", "audits"))
        logging.getLogger("thesys.test").warning("Semantic retrieval failed project=p type=Timeout")
        runlog.JOB.reset(token)
        logging.getLogger("thesys.test").warning("Unrelated")
        text = run_report.report("a1")
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
    assert "sem_trechos_recuperados 1" in text and "Sem evidência: 1" in text
    assert "Semantic retrieval failed" in text and "Unrelated" not in text


def test_diagnostic_endpoint_requires_the_owner(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from thesys import api, db as database
    monkeypatch.setattr(database, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", database.dump({"a": "token-diagnostico-a-0123456789", "b": "token-diagnostico-b-0123456789"}))
    with TestClient(api.app, headers={"Authorization": "Bearer token-diagnostico-a-0123456789"}) as client:
        project = client.post("/projects", json={"name": "P"}).json()["id"]
        with database.db() as conn:
            conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status) VALUES('t',?,'thesis','pdf','T','x','ready')", (project,))
            conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,status)
                            VALUES('a1',?,'t','{}','[]','','m','p','completed')""", (project,))
        response = client.get("/audits/a1/diagnostic")
        assert response.status_code == 200 and "# Relatório da análise a1" in response.text
        other = client.get("/audits/a1/diagnostic", headers={"Authorization": "Bearer token-diagnostico-b-0123456789"})
        assert other.status_code == 404

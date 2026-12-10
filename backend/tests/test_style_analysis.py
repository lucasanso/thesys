import json
import string

import pytest
from fastapi.testclient import TestClient

from thesys import db
from thesys.api import app
from thesys.calibrate_style import calibrate
from thesys.style_analysis import inspect_excerpt, windows

HIGH = " ".join(
    "Além disso, o protocolo descreve a coleta e relata os mesmos resultados do ensaio para os equipamentos selecionados."
    for _ in range(8)
)
TOKEN = "local-secret-for-style-test-0123"


def labeled_fixture():
    for partition, offset in (("calibracao", 0), ("validacao", 30)):
        for index in range(30):
            suffix = string.ascii_lowercase[(offset + index) // 26] + string.ascii_lowercase[(offset + index) % 26]
            varied = []
            for sentence, length in enumerate((9, 20, 41, 10, 48, 17)):
                varied.append(" ".join(suffix + string.ascii_lowercase[sentence] + string.ascii_lowercase[i // 26]
                                       + string.ascii_lowercase[i % 26] for i in range(length)) + ".")
            yield {"group": partition + str(index % 5), "split": partition, "label": "humano", "text": " ".join(varied)}
            yield {"group": partition + str(index % 5), "split": partition, "label": "ia", "text": HIGH + " Nota " + suffix + "."}


def test_style_score_and_sample_boundaries():
    assert inspect_excerpt("Um trecho curto.")["score"] is None
    assert inspect_excerpt(HIGH)["score"] > 70
    assert inspect_excerpt(HIGH)["estimate"] is None
    text = HIGH + " " + HIGH + " " + HIGH
    ranges = list(windows(text))
    assert len(ranges) > 1
    assert all(text[start:end] == excerpt for start, end, excerpt in ranges)
    assert all(120 <= inspect_excerpt(excerpt)["words"] <= 320 for _, _, excerpt in ranges)


def test_calibration_checks_validation_and_group_overlap():
    rows = list(labeled_fixture())
    calibration = calibrate(rows, "Amostra para teste automatizado")
    estimate = inspect_excerpt(HIGH, calibration)["estimate"]
    assert estimate["percent"] > 80 and estimate["samples"] == 30
    assert estimate["interval"][0] < estimate["percent"] <= estimate["interval"][1]
    reversed_validation = [
        {**row, "label": "humano" if row["label"] == "ia" else "ia"} if row["split"] == "validacao" else row
        for row in rows
    ]
    with pytest.raises(ValueError, match="frequência-base"):
        calibrate(reversed_validation, "Sem desempenho útil")
    rows[-1]["group"] = rows[0]["group"]
    with pytest.raises(ValueError, match="duas partições"):
        calibrate(rows, "Partições contaminadas")


def test_style_endpoint_protects_pdfs_and_requires_calibration_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", json.dumps({"teste": TOKEN, "outro": TOKEN + "-other"}))
    monkeypatch.delenv("STYLE_CALIBRATION_PATH", raising=False)
    auth = {"Authorization": "Bearer " + TOKEN}
    with TestClient(app, headers=auth) as client:
        project = client.post("/projects", json={"name": "Teste"}).json()["id"]
        other = client.post("/projects", json={"name": "Outro projeto"}).json()["id"]
        url = f"/projects/{project}/style-analysis"
        result = client.post(url, json={"text": HIGH}).json()
        assert result["results"][0]["score"] > 70
        assert result["results"][0]["estimate"] is None
        path = tmp_path / "calibracao.json"
        path.write_text(json.dumps(calibrate(labeled_fixture(), "Amostra de teste")), encoding="utf-8")
        monkeypatch.setenv("STYLE_CALIBRATION_PATH", str(path))
        assert client.post(url, json={"text": HIGH}).json()["results"][0]["reason"] == "perfil_nao_confirmado"
        assert client.post(url, json={"text": HIGH, "profile_confirmed": True}).json()["results"][0]["estimate"]
        assert client.post(url, json={"text": "     "}).status_code == 422

        with db.db() as conn:
            conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status)
                            VALUES ('pdf',?,'thesis','pdf','Tese','hash','ready')""", (project,))
            conn.executemany("INSERT INTO pages VALUES ('pdf',?,?,NULL,?)", [(1, HIGH, 0), (2, HIGH, 1)])
        assert client.post(url, headers={"Authorization": "Bearer " + TOKEN + "-other"},
                           json={"document": "pdf"}).status_code == 404
        assert client.post(f"/projects/{other}/style-analysis", json={"document": "pdf"}).status_code == 404
        assert client.post(url, json={"document": "pdf", "last": 3}).status_code == 422
        pages = client.post(url, json={"document": "pdf", "last": 2, "profile_confirmed": True}).json()["results"]
        assert pages[0]["page"] == 1 and pages[0]["estimate"]
        assert pages[1]["page"] == 2 and pages[1]["reason"] == "extracao_em_revisao" and pages[1]["score"] is None

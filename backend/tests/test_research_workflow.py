import json

import httpx
import pytest
from fastapi.testclient import TestClient

from thesys import crossref, db
from thesys.api import app
from thesys.audit import citation_preview, resolve
from thesys.revision import compare
from thesys.worker import process_once

TOKEN = "token-for-research-workflow-012"
AUTH = {"Authorization": "Bearer " + TOKEN}
OTHER = {"Authorization": "Bearer " + TOKEN + "-other"}
ORIGINAL = ("O referencial teórico descreve os instrumentos.\n\n"
            "No piloto controlado, o grupo obteve ganho de 12% na métrica principal.\n\n"
            "Este registro foi descartado após coleta.\n\n"
            "As conclusões permanecem limitadas ao estudo.\n\n"
            "O apêndice contém provas complementares.")
REVISED = ("O referencial teórico descreve os instrumentos.\n\n"
           "No piloto controlado, o grupo obteve ganho de 18% na métrica principal.\n\n"
           "Novas observações foram anotadas na planilha.\n\n"
           "O apêndice contém provas complementares.\n\n"
           "As conclusões permanecem limitadas ao estudo.")


def page(text, number=1, review=False):
    return {"number": number, "text": text, "review": review}


def test_revision_preserves_loci_and_all_change_categories():
    comparison = compare([page(ORIGINAL, 2)], [page(REVISED, 9)])
    assert comparison["counts"] == {"unchanged": 2, "modified": 1, "added": 1, "removed": 1, "moved": 1}
    changed = next(item for item in comparison["changes"] if item["kind"] == "modified")
    assert changed["before"]["page"] == 2 and changed["after"]["page"] == 9
    assert ORIGINAL[changed["before"]["start"]:changed["before"]["end"]] == changed["before"]["text"]
    assert REVISED[changed["after"]["start"]:changed["after"]["end"]] == changed["after"]["text"]
    assert {"type": "removed", "text": "12"} in changed["diff"]
    assert {"type": "added", "text": "18"} in changed["diff"]


def test_revision_tolerates_layout_and_refuses_uncertain_extraction():
    comparison = compare([page("Palavras preservadas com o mesmo sentido.")],
                         [page("Palavras  preservadas\ncom o mesmo sentido.", 2)])
    assert comparison["counts"]["unchanged"] == 1
    assert comparison["changes"] == []
    assert compare([page("Mediu 50 m² de área total.")],
                   [page("Mediu 50 m2 de área total.")])["counts"]["modified"] == 1
    with pytest.raises(ValueError, match="marcada para revisão"):
        compare([page(ORIGINAL, review=True)], [page(REVISED)])


def test_local_citation_preview_distinguishes_missing_ambiguous_and_found():
    parts = [
        {"text": "Logo (Silva, 2024; Pires, 2022), seguido de [1–2].", "page": 1, "review": False},
        {"text": "Concorda (Pires, 2022) com DOI 10.1000/e1.", "page": 2, "review": False},
        {"text": "(Trecho, 2001)", "page": 3, "review": True},
    ]
    corpus = [
        {"id": "a", "metadata": {"doi": "10.1000/e1"}},
        {"id": "b", "metadata": {"authors": "Silva", "year": 2024}},
        {"id": "c", "metadata": {"authors": "Silva", "year": 2024}},
    ]
    bibliography = "[1] Silva. Trabalho A. 2024.\n[2] Estudo B. 10.1000/e1"
    result = citation_preview(parts, bibliography, corpus)
    assert result["counts"] == {"located": 2, "missing": 1, "ambiguous": 2}
    assert next(item for item in result["pending"] if item["citation"] == "Pires, 2022")["pages"] == [1, 2]


def test_reference_resolution_prefers_exact_title_to_author_and_year():
    articles = [
        {"id": "correct", "metadata": {"title": "Resultados do primeiro estudo", "authors": "Silva", "year": 2024}},
        {"id": "other", "metadata": {"title": "Resultados do segundo estudo", "authors": "Silva", "year": 2024,
                                     "doi": "10.1000/outra"}},
    ]
    bib = "[1] Silva. Resultados do primeiro estudo. 2024. DOI 10.1000/primeiro."
    assert resolve("[1]", bib, articles) == ["correct"]
    assert resolve("Silva, 2024", bib, articles) == ["correct"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", json.dumps({"user": TOKEN, "other": TOKEN + "-other"}))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    with TestClient(app, headers=AUTH) as client:
        project_id = client.post("/projects", json={"name": "Pesquisa"}).json()["id"]
        yield client, project_id


def test_revision_http_is_local_and_project_scoped(project):
    client, project_id = project
    base = "/projects/" + project_id
    before = client.post(base + "/text", json={"name": "V1", "text": ORIGINAL}).json()["id"]
    after = client.post(base + "/text", json={"name": "V2", "text": REVISED}).json()["id"]
    command = "/compare-revisions"
    selection = {"before": {"document": before}, "after": {"document": after}}
    assert client.post(base + command, json=selection).status_code == 422
    assert process_once() and process_once()
    assert client.post(base + command, headers=OTHER, json=selection).status_code == 404
    assert client.post(base + command, json={**selection, "after": {"document": before}}).status_code == 422
    assert client.post(base + command, json={**selection, "after": {"document": after, "last": 2}}).status_code == 422
    other_project = client.post("/projects", json={"name": "Outra pesquisa"}).json()["id"]
    assert client.post(f"/projects/{other_project}/compare-revisions", json=selection).status_code == 404
    response = client.post(base + command, json=selection)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.json()["counts"]["modified"] == 1
    with db.db() as conn:
        assert conn.execute("SELECT count(*) FROM usage").fetchone()[0] == 0


def test_crossref_is_explicit_read_only_and_constrained(project, monkeypatch):
    client, project_id = project
    doi = "10.1038/nphys1170"
    record = {"title": "Measured measurement", "authors": "", "year": 2008, "doi": doi}
    article_id = "test-article"
    with db.db() as conn:
        conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status,metadata)
                        VALUES (?,?,'article','pdf','A.pdf','hash','ready',?)""",
                     (article_id, project_id, json.dumps(record)))
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        request = httpx.Request("GET", url)
        return httpx.Response(200, request=request, json={"message": {
            "DOI": doi, "title": ["Measured measurement"], "author": [{"given": "Markus", "family": "Aspelmeyer"}],
            "issued": {"date-parts": [[2009]]},
        }})

    monkeypatch.setattr(crossref.httpx, "get", get)
    url = f"/documents/{article_id}/verify-doi"
    assert client.post(url, headers=OTHER).status_code == 404
    assert not calls
    response = client.post(url)
    assert response.status_code == 200
    assert calls[0][0] == "https://api.crossref.org/works/10.1038%2Fnphys1170"
    assert [item["state"] for item in response.json()["comparison"]] == ["match", "missing", "different"]
    library = client.get(f"/projects/{project_id}/documents").json()
    assert library[0]["metadata"] == record

    monkeypatch.setattr(crossref.httpx, "get", lambda url, **_: httpx.Response(404, request=httpx.Request("GET", url)))
    assert client.post(url).json() == {"doi": doi, "status": "not_found"}
    monkeypatch.setattr(crossref.httpx, "get", lambda url, **_: httpx.Response(429, request=httpx.Request("GET", url)))
    assert client.post(url).status_code == 503
    assert client.patch(f"/documents/{article_id}/metadata", json={**record, "doi": None}).status_code == 200
    assert client.post(url).status_code == 422

from fastapi.testclient import TestClient

from thesys import api, db, worker
from thesys.judgment import official_reference
from thesys.retrieval import retrieve


def test_saved_web_source_matches_project_institution_alias(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(worker, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", '{"test":"library-fixture-auth-token"}')
    monkeypatch.setenv("QDRANT_URL", "")
    html = b"""<!doctype html><html><head><title>ignored header</title></head><body>
    <script>untrustedScript()</script><p>O boletim registrou resultados da pesquisa populacional.</p></body></html>"""

    with TestClient(api.app, headers={"Authorization": "Bearer library-fixture-auth-token"}) as client:
        project = client.post("/projects", json={"name": "Fontes oficiais"}).raise_for_status().json()["id"]
        path = f"/projects/{project}"
        saved = client.post(path + "/documents", data={"kind": "pagina_web"},
                            files={"files": ("boletim.html", html, "text/html")}).raise_for_status().json()
        document = saved["documents"][0]["id"]
        assert worker.process_once()
        assert client.put(path + "/institution-aliases", json={
            "aliases": {"OPR": ["Observatório Populacional Regional"]}
        }).raise_for_status().json()["aliases"]["opr"] == ["Observatório Populacional Regional"]
        meta = {"title": "Boletim anual", "authors": "Observatório Populacional Regional",
                "year": 2022, "url": "https://example.org/boletim"}
        assert client.patch(f"/documents/{document}/metadata", json=meta).is_success
        text = client.get(f"/documents/{document}/pages/1").raise_for_status().json()["text"]
        assert "pesquisa populacional" in text and "untrustedScript" not in text and "ignored header" not in text
        assert retrieve(project, "resultados pesquisa populacional", [document])[0]["format"] == "html"
        target = client.post(path + "/text", json={"name": "Tese", "text": "A amostra foi analisada (OPR, 2022)."})
        target = target.raise_for_status().json()["id"]
        assert worker.process_once()
        preview = client.get(path + f"/documents/{target}/citations").raise_for_status().json()
        assert preview["counts"] == {"located": 1, "ambiguous": 0, "missing": 0}


def test_numeric_institutional_result_links_only_the_matching_publication():
    claim = {"citation": "(IBGE, 2022)", "quote": "Havia 782.721 pessoas com 90 anos ou mais (IBGE, 2022)."}
    metadata = {"authors": "Instituto Brasileiro de Geografia e Estatística", "year": 2022, "url": "https://example.org/2022"}
    run = {"corpus": [{"id": "matched", "metadata": metadata},
                      {"id": "wrong", "metadata": {**metadata, "year": 2021, "url": "https://example.org/2021"}}]}
    assert official_reference(run, claim, ["matched"])["official_url"] == metadata["url"]
    assert "official_url" not in official_reference(run, claim, ["wrong"])

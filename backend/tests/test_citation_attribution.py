import csv
import io

import pymupdf
import pytest
from fastapi.testclient import TestClient

from thesys import audit, comparison, db, judgment, worker
from thesys.api import app
from thesys.citations import citation_attribution
from thesys.segmentation import excerpt_spans, split_thesis


def classify(pages, limit=3):
    parts, _ = split_thesis(
        [{"number": page, "text": text, "review": False} for page, text in pages],
        {"citation_inheritance_paragraphs": limit},
    )
    return {part["text"][first:last]: citation_attribution(part, first, last)
            for part in parts for first, last in excerpt_spans(part["text"]).values()}


def test_inheritance_is_directional_bounded_and_reset_at_subsection_boundaries():
    findings = classify([
        (1, "2.1 Aprendizagem\n\n“Esta primeira frase não usa fonte.” "
            "A prática é eficaz (Silva, 2020). Outro resultado se mantém. A carga mudou (Souza, 2022). "
            "A variação foi observada."),
        (2, "Esses autores repetiram o experimento.\n\nO ensaio estimou a retenção.\n\n"
            "2.2 Medidas\n\nThe authors measured retention."),
    ])
    assert findings["“Esta primeira frase não usa fonte.”"]["citation_origin"] == "sem_atribuicao"
    assert findings["A prática é eficaz (Silva, 2020)."]["citation_origin"] == "explicita"
    assert findings["Outro resultado se mantém."]["citation"] == "(Silva, 2020)"
    assert findings["A variação foi observada."]["citation"] == "(Souza, 2022)"
    anaphoric = findings["Esses autores repetiram o experimento."]
    assert anaphoric["citation_origin"] == "herdada" and anaphoric["citation_location"]["page"] == 1
    assert findings["O ensaio estimou a retenção."]["citation_origin"] == "sem_atribuicao"
    assert findings["The authors measured retention."]["citation_origin"] == "sem_atribuicao"


@pytest.mark.parametrize("limit", [0, 1, 3])
def test_inheritance_from_single_source_in_the_first_paragraph(limit):
    followers = [f"O resultado foi medido na etapa {number}." for number in range(1, 5)]
    findings = classify([(1, "\n\n".join(["1.1 Aprendizado", "A prática ajudou [1].", *followers]))], limit)
    assert [findings[text]["citation_origin"] for text in followers] == [
        "herdada" if index < limit else "sem_atribuicao" for index in range(4)
    ]


def test_markers_and_context_survive_a_split_paragraph():
    text = "Segundo Silva et al. (2020), o método melhorou a retenção. " + "O resultado persistiu nos ensaios. " * 90
    parts, _ = split_thesis([{"number": 1, "text": text, "review": False}], {}, size=1400)
    assert len(parts) > 1
    first, last = next(iter(excerpt_spans(parts[-1]["text"]).values()))
    inherited = citation_attribution(parts[-1], first, last)
    assert inherited["citation_origin"] == "herdada"
    assert text[inherited["citation_location"]["start"]:inherited["citation_location"]["end"]].endswith("Silva et al. (2020)")


@pytest.mark.parametrize("route", ["audits", "analysis"])
def test_audits_classify_and_export_all_origins(tmp_path, monkeypatch, route):
    token = "token-de-teste-de-atribuicao"
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", '{"researcher":"' + token + '"}')
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    passage = "O treinamento aumentou a retenção de conteúdo nos adultos que repetiram os exercícios."
    paragraphs = [
        "O treinamento aumentou a retenção de conteúdo nos adultos (Bandura, 2001).",
        "Esses autores observaram mais retenção de conteúdo nos adultos após o treino.",
        "Segundo o modelo de Bandura, repetir os exercícios aumentou a retenção de conteúdo nos adultos.",
        "O treinamento aumentou a retenção de conteúdo nos adultos que repetiram os exercícios.",
        "O cultivo de camomila exigiu solo arenoso durante a estação de inverno.",
    ]

    def extract(project, run, step, prompt, payload, schema, **kwargs):
        assert step == "claims"
        return {"claims": [{"first_span": row["id"], "last_span": row["id"], "citation": "", "claim": row["text"]}
                           for row in payload["thesis_excerpt"]]}

    def judge(project, run, step, prompt, payload, schema, **kwargs):
        sources = payload.get("sources", payload.get("cited_evidence"))
        assert "camomila" not in payload.get("material", payload.get("claim", ""))
        assert any(passage in source["text"] for source in sources)
        return {"verdict": "sustentada", "rationale": "A fonte relata o aumento de retenção.", "needs_review": False,
                "issue_types": [], "recommendation": "", "missing_information": [],
                "scope_checks": {"population": "direto", "measure": "direto", "conditions": "direto", "result_form": "outro"},
                "evidence": [{"chunk_id": next(source["chunk_id"] for source in sources if passage in source["text"]),
                              "quote": passage}]}

    monkeypatch.setattr(audit, "call", extract)
    monkeypatch.setattr(judgment, "call", judge)
    monkeypatch.setattr(comparison, "call", judge)

    def pdf_bytes(lines):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for index, line in enumerate(lines):
                page.insert_text((40, 45 + 40 * index), line)
            return pdf.tobytes()

    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        project = client.post("/projects", json={"name": "Atribuição"}).raise_for_status().json()["id"]
        path = f"/projects/{project}"
        client.patch(path, json={"consent": True}).raise_for_status()
        article = client.post(path + "/documents", files={"files": ("artigo.pdf", pdf_bytes([passage]), "application/pdf")}
                              ).raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        client.patch(f"/documents/{article}/metadata", json={"authors": "Bandura, A.", "year": 2001, "title": "Retenção de conteúdo"}
                     ).raise_for_status()
        original = pdf_bytes(paragraphs)
        document = client.post(path + "/documents", data={"kind": "thesis"},
                               files={"files": ("tese.pdf", original, "application/pdf")}
                               ).raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        queued = client.post(path + "/" + route, json={"document": document}).raise_for_status().json()
        run = f"/audits/{queued['id']}"
        assert worker.process_once()
        report = client.get(run + "/export/json").raise_for_status().json()
        assert report["status"] == "completed"
        origins = ["explicita", "herdada", "mencao_autoral", "inferida_rag", "sem_atribuicao"]
        by_line = {row["quote"]: row for row in report["results"]}
        assert [by_line[line]["citation_origin"] for line in paragraphs] == origins
        assert by_line[paragraphs[2]]["citation_mention"] == "Bandura"
        assert by_line[paragraphs[3]]["citation"] == ""
        assert by_line[paragraphs[3]]["evidence"][0]["document"] == article
        assert by_line[paragraphs[4]]["verdict"] == "sem atribuição"
        assert report["metrics"]["iff"] == 100 and report["metrics"]["iff_denominator"] == 2
        assert report["metrics"]["attribution_rate"] == 80
        assert report["metrics"]["iff_by_origin"]["inferida_rag"] == 100
        csv_rows = csv.DictReader(io.StringIO(client.get(run + "/export/csv").raise_for_status().text))
        assert [row["citation_origin"] for row in csv_rows] == origins
        annotated = client.get(run + "/export/pdf-annotated").raise_for_status().content
        with pymupdf.open(stream=annotated, filetype="pdf") as pdf:
            notes = [item.info["content"] for item in pdf[0].annots()]
            assert len(notes) == 5 and all(any(f"({origin})" in note for note in notes) for origin in origins)
        assert client.get(f"/documents/{document}/file").raise_for_status().content == original

        filtered = client.post(path + "/" + route, json={"document": document, "citation_only": True}).raise_for_status().json()
        assert worker.process_once()
        filtered_report = client.get(f"/audits/{filtered['id']}/results").raise_for_status().json()
        assert [row["citation_origin"] for row in filtered_report["results"]] == origins[:2]

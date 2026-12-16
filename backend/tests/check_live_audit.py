"""Exercise a running Thesys instance from PDF upload to real-LLM report exports."""
import argparse
import csv
import json
import os
import secrets
from pathlib import Path

import pymupdf
from docx import Document
from playwright.sync_api import expect, sync_playwright

SUPPORTED = "O grupo A apresentou ganho de 12% na acurácia"
CONTRADICTED = "O grupo B apresentou ganho de 30% na acurácia"
MISSING = "O grupo C apresentou ganho de 10% na acurácia"
ARTICLE_TITLE = "Avaliação controlada da acurácia"


def write_pdf(path, title, pages, author=""):
    with pymupdf.open() as pdf:
        for lines in pages:
            page = pdf.new_page()
            for i, line in enumerate(lines):
                page.insert_text((45, 75 + 48 * i), line)
        pdf.set_metadata({"title": title, "author": author})
        pdf.save(path)


def fixtures(folder, single_claim=False):
    article, thesis = folder / "artigo-sintetico.pdf", folder / "tese-sintetica.pdf"
    write_pdf(article, ARTICLE_TITLE, [
        [ARTICLE_TITLE, "Silva, 2024", "O ensaio comparou dois grupos em condições controladas."],
        ["Resultados", "O grupo A apresentou ganho de 12% na acurácia.",
         "O grupo B apresentou ganho de 7% na acurácia."],
    ], author="Silva")
    claims = [(SUPPORTED, "(Silva, 2024)"), (CONTRADICTED, "(Silva, 2024)"), (MISSING, "(Pires, 2022)")]
    write_pdf(thesis, "Tese sintética", [
        [f"{claim} {citation}." for claim, citation in (claims[:1] if single_claim else claims)],
        ["Referências", f"Silva, P. {ARTICLE_TITLE}. 2024.",
         "Pires, R. Estudo sintético de acurácia. 2022."],
    ])
    return article, thesis


def assert_exports(folder, expected_model, single_claim=False):
    report = json.loads((folder / "auditoria.json").read_text())
    with (folder / "auditoria.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert report["status"] == "completed"
    assert report["model"] == expected_model
    assert report["usage"]["input"] > 0 and report["usage"]["output"] > 0
    assert report["pages_processed"] == report["pages_in_scope"] == 1
    findings = report["results"]
    count = 1 if single_claim else 3
    assert len(rows) == len(findings) == count
    assert len({item["claim_id"] for item in findings}) == count
    with pymupdf.open(folder / "artigo-sintetico.pdf") as pdf:
        page_text = {
            i: "\n\n".join(block[4].strip() for block in page.get_text("blocks", sort=True) if block[6] == 0)
            for i, page in enumerate(pdf, 1)
        }
    expected = {SUPPORTED: "sustentada"}
    if not single_claim:
        expected.update({CONTRADICTED: "contraditória", MISSING: "fonte não disponível"})
    for original, verdict in expected.items():
        item, = (i for i in findings if original in i["quote"])
        assert item["verdict"] == verdict, item
        assert item["location"]["page"] == 1
        row, = (row for row in rows if row["claim"] == item["claim"])
        for field in ("citation", "verdict", "rationale", "recommendation"):
            assert row[field] == item[field], field
        for field in ("location", "evidence", "review"):
            assert json.loads(row[field]) == item[field], field
        for evidence in item["evidence"]:
            assert page_text[evidence["page"]][evidence["start"]:evidence["end"]] == evidence["quote"]
        if verdict == "fonte não disponível":
            assert not item["evidence"] and item["needs_review"]
            assert item["confidence"]["score"] is None and not row["confidence_score"]
        else:
            number = "12%" if verdict == "sustentada" else "7%"
            assert any(number in evidence["quote"] and evidence["page"] == 2 for evidence in item["evidence"])
            assert 0 < item["confidence"]["score"] <= 100
            assert int(row["confidence_score"]) == item["confidence"]["score"]
    assert report["metrics"]["iff"] == (100 if single_claim else 50)
    assert abs(report["metrics"]["coverage"] - (100 if single_claim else 200 / 3)) < 0.01
    with pymupdf.open(folder / "auditoria.pdf") as pdf:
        assert "Relatório de auditoria Thesys" in pdf[0].get_text()
    assert any("Relatório de auditoria Thesys" in item.text for item in Document(folder / "auditoria.docx").paragraphs)
    print(json.dumps({key: report[key] for key in ("model", "status", "metrics", "usage")}, ensure_ascii=False))


def check(url, token, model, folder, chromium, single_claim=False):
    article, thesis = fixtures(folder, single_claim)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chromium)
        page = browser.new_page(accept_downloads=True)
        page.goto(url)
        page.get_by_label("Token de acesso").fill(token)
        page.get_by_role("button", name="Entrar", exact=True).click()
        page.get_by_role("button", name="Novo projeto", exact=True).click()
        project = "Auditoria E2E " + secrets.token_hex(4)
        page.get_by_label("Nome do projeto").fill(project)
        page.get_by_role("button", name="Criar projeto", exact=True).first.click()
        expect(page.get_by_role("heading", name=project)).to_be_visible()
        page.get_by_role("button", name="Biblioteca", exact=True).click()

        for path, kind in ((article, "article"), (thesis, "thesis")):
            page.get_by_label("Tipo de documento").select_option(kind)
            page.get_by_label("Arquivos PDF").set_input_files(path)
            page.get_by_role("button", name="Importar PDFs", exact=True).click()
            # The status counts every PDF of the project; the list shows only the reference articles.
            expect(page.locator(".pdf-status")).to_contain_text(
                "1 processado" if kind == "article" else "2 processados", timeout=60_000)

        page.get_by_role("button", name="Configurações", exact=True).click()
        consent = page.get_by_role("checkbox", name="Autorizo o envio", exact=False)
        consent.click()
        expect(consent).to_be_checked()
        headers = {"Authorization": "Bearer " + token}
        projects = page.request.get(url + "/api/projects", headers=headers).json()
        project_id = next(item["id"] for item in projects if item["name"] == project)
        origin = url + f"/api/projects/{project_id}"
        docs = page.request.get(origin + "/documents", headers=headers).json()
        thesis_id = next(item["id"] for item in docs if item["name"] == thesis.name)

        def open_standard_audit(previous=None):
            response = page.request.post(origin + "/audits", headers=headers, data={"document": thesis_id, "first": 1, "last": 1})
            assert response.status == 202
            page.reload()
            page.get_by_role("button", name="Auditorias", exact=True).click()
            runs = page.locator(".run-row").filter(has_text=thesis.name)
            expect(runs).to_have_count(2 if previous else 1)
            runs.first.click()

        open_standard_audit()
        expect(page.get_by_role("heading", name="Relatório de auditoria")).to_be_visible()
        terminal = page.get_by_text("Concluída", exact=True).or_(
            page.get_by_text("Pausada", exact=True)
        ).or_(page.get_by_text("Falhou", exact=True))
        expect(terminal).to_be_visible(timeout=540_000)
        for format in ("json", "csv", "pdf", "docx"):
            with page.expect_download() as transfer:
                page.get_by_role("button", name=format.upper(), exact=True).click()
            transfer.value.save_as(folder / f"auditoria.{format}")
        assert terminal.text_content() == "Concluída", page.locator("main").inner_text()
        assert_exports(folder, model, single_claim)
        expect(page.get_by_text("Confiança estimada", exact=True)).to_have_count(1 if single_claim else 3)
        page.get_by_role("button", name=article.name + " · p. 2", exact=True).first.click()
        viewer = page.get_by_role("dialog", name="Visualizador de evidência")
        expect(viewer.get_by_label("Página 2 do PDF")).to_be_visible()
        page.keyboard.press("Escape")
        initial = json.loads((folder / "auditoria.json").read_text())
        open_standard_audit(previous=initial)
        expect(page.get_by_role("heading", name="Relatório de auditoria")).to_be_visible()
        expect(page.get_by_text("Concluída", exact=True)).to_be_visible(timeout=30_000)
        with page.expect_download() as transfer:
            page.get_by_role("button", name="JSON", exact=True).click()
        transfer.value.save_as(folder / "auditoria-repetida.json")
        repeated = json.loads((folder / "auditoria-repetida.json").read_text())
        assert initial["id"] != repeated["id"]
        assert repeated["status"] == "completed"
        assert repeated["usage"]["calls"] == repeated["usage"]["input"] == repeated["usage"]["output"] == 0
        assert repeated["metrics"] == initial["metrics"] and repeated["results"] == initial["results"]
        print(f"Reexecução validada: {initial['usage']['calls']} chamadas na primeira, zero na segunda.")
        browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--chromium")
    parser.add_argument("--single-claim", action="store_true", help="Verifica uma afirmação para limitar as chamadas.")
    args = parser.parse_args()
    token = os.environ.get("THESYS_TEST_APP_TOKEN")
    if not token:
        parser.error("Set THESYS_TEST_APP_TOKEN to a token for the isolated test instance")
    args.artifacts.mkdir(parents=True)
    check(args.url, token, args.model, args.artifacts, args.chromium, args.single_claim)


if __name__ == "__main__":
    main()

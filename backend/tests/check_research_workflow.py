"""Exercise the local researcher UI with synthetic documents and an optional public DOI."""
import argparse
import json
import os
import re
import secrets
from pathlib import Path
from zipfile import ZipFile

import pymupdf
from playwright.sync_api import expect, sync_playwright

INTRODUCTION = "Os instrumentos desta tese foram calibrados durante o estudo piloto."
RESULT = "No piloto, o grupo obteve ganho de {percent}% na métrica principal (Silva, 2026)."
STYLE_SAMPLE = " ".join([
    "Nesse sentido, o protocolo estabeleceu critérios de coleta e manteve as mesmas etapas durante todo o ensaio experimental."
] * 8)


def make_pdf(path, pages):
    with pymupdf.open() as pdf:
        for content in pages:
            pdf.new_page().insert_text((48, 72), content)
        pdf.save(path)


def upload(page, kind, paths, expected_pdf_buttons):
    page.get_by_label("Tipo de documento").select_option(kind)
    page.get_by_label("Arquivos PDF", exact=True).set_input_files(paths)
    page.get_by_role("button", name="Importar PDFs", exact=True).click()
    if kind == "thesis":
        # Thesis versions stay out of the knowledge base list; they are reached through "Comparar versões".
        expect(page.get_by_role("button", name="Comparar versões")).to_be_visible(timeout=90_000)
        return
    expect(page.get_by_role("button", name="Abrir PDF", exact=False)).to_have_count(expected_pdf_buttons, timeout=90_000)


def check_login_errors(page):
    route_pattern = "**/api/projects"
    token_field = page.get_by_label("Token de acesso")
    enter = page.get_by_role("button", name="Entrar", exact=True)
    alert = page.get_by_role("alert")

    token_field.fill("token-de-teste-invalido-sem-cadastro")
    enter.click()
    expect(alert).to_have_text("Token de acesso inválido.")

    for status, message in ((401, "reabra a prévia"), (502, "HTTP 502"), (200, "devolveu uma página")):
        page.route(route_pattern, lambda route: route.fulfill(status=status, content_type="text/html",
                                                              body="<title>Resposta do proxy</title>"))
        enter.click()
        expect(alert).to_contain_text(message)
        page.unroute(route_pattern)

    page.route(route_pattern, lambda route: route.abort("internetdisconnected"))
    enter.click()
    expect(alert).to_contain_text("Não foi possível conectar ao Thesys.")
    page.unroute(route_pattern)


def paste(field, text):
    field.evaluate("""(field, text) => {
        const data = new DataTransfer()
        data.setData('text/plain', text)
        return field.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}))
    }""", text)


def check_preferences(page):
    settings = page.get_by_role("button", name="Configurações", exact=True)
    settings.click()
    page.get_by_role("radio", name="Escuro", exact=True).check()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    shortcuts = page.locator(".shortcut-order li")
    default_order = shortcuts.locator(".shortcut-label").all_text_contents()
    shortcuts.nth(1).get_by_role("button", name="Subir", exact=False).press("Enter")
    expect(shortcuts.first.locator(".shortcut-label")).to_have_text(default_order[1])
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    settings.click()
    expect(shortcuts.first.locator(".shortcut-label")).to_have_text(default_order[1])
    shortcuts.first.locator("[data-drag-handle]").drag_to(shortcuts.nth(2))
    expect(shortcuts.nth(2).locator(".shortcut-label")).to_have_text(default_order[1])
    page.get_by_role("button", name="Restaurar ordem padrão").click()
    expect(shortcuts.locator(".shortcut-label")).to_have_text(default_order)
    page.get_by_role("radio", name="Sistema", exact=True).check()
    assert page.locator("html").get_attribute("data-theme") is None


def check_sections(page, thesis):
    page.get_by_role("button", name="Análise profunda", exact=True).click()
    page.get_by_role("button", name="Seções da tese", exact=True).click()
    page.get_by_label("PDF da tese").select_option(label=thesis.name)
    add = page.get_by_role("button", name="Adicionar seção", exact=True)
    add.click()
    section_pages = page.get_by_role("textbox", name="Páginas", exact=True)
    prepare = page.get_by_role("button", name="Preparar análise da seção", exact=True)
    start = page.get_by_role("button", name="Iniciar análise da seção", exact=True)
    section_pages.first.fill("3")
    expect(prepare).to_be_disabled()
    section_pages.first.fill("1")
    add.click()
    page.get_by_label("Nome da seção", exact=True).last.fill("Resultados")
    section_pages.last.fill("1")
    page.get_by_role("button", name="Salvar seções", exact=True).click()
    expect(page.get_by_text("Há páginas repetidas", exact=False)).to_be_visible()
    section_pages.last.fill("2")
    page.get_by_role("button", name="Salvar seções", exact=True).click()
    expect(page.get_by_text("Seções salvas.")).to_be_visible()
    prepare.click()
    expect(start).to_be_visible()
    select = page.get_by_role("radio", name="Selecionar", exact=True)
    select.first.check()
    expect(start).to_have_count(0)
    select.last.check()
    prepare.click()
    start.click()
    expect(page.get_by_text("Páginas da seção 2", exact=True)).to_be_visible()
    page.get_by_role("button", name="Auditorias", exact=True).click()
    page.get_by_label("Filtrar por tipo de material").select_option("thesis")
    page.get_by_label("Filtrar por idioma").select_option("")
    page.get_by_label("Filtrar por seção da tese").select_option("Resultados")
    expect(page.get_by_role("button", name=thesis.name, exact=False)).to_have_count(1)


def check(url, token, folder, chromium, verify_crossref):
    before, after, article = (folder / name for name in ("tese-v1.pdf", "tese-v2.pdf", "artigo-doi.pdf"))
    make_pdf(before, [INTRODUCTION, RESULT.format(percent=12)])
    make_pdf(after, [INTRODUCTION, RESULT.format(percent=18)])
    make_pdf(article, ["Measured measurement — artigo bibliográfico público. 10.1038/nphys1170"])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chromium)
        page = browser.new_page(viewport={"width": 1280, "height": 850}, accept_downloads=True)
        page.set_default_timeout(10_000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        check_login_errors(page)
        page.get_by_label("Token de acesso").fill(token)
        page.get_by_role("button", name="Entrar", exact=True).click()
        page.get_by_role("button", name="Novo projeto", exact=True).click()
        project_options = page.get_by_role("combobox", name="Projeto", exact=True).locator('option:not([value=""])')
        existing_projects = project_options.all_text_contents()
        title = "Pesquisa local " + secrets.token_hex(4)
        page.get_by_label("Nome do projeto").fill(title)
        page.get_by_role("button", name="Criar projeto", exact=True).first.click()
        expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
        check_preferences(page)

        page.get_by_role("button", name="Biblioteca", exact=True).click()
        upload(page, "thesis", [before, after], 2)
        page.get_by_role("button", name="Comparar versões", exact=True).click()
        page.get_by_role("combobox", name="Versão original", exact=True).select_option(label=before.name)
        page.get_by_role("combobox", name="Versão revisada", exact=True).select_option(label=after.name)
        page.get_by_role("button", name="Comparar documentos", exact=True).click()
        result = page.get_by_role("region", name="Resultado da comparação")
        expect(result.locator("del")).to_have_text("12")
        expect(result.locator("ins")).to_have_text("18")
        page.screenshot(path=str(folder / "comparacao-desktop.png"))
        with page.expect_download() as download:
            result.get_by_role("button", name="Exportar JSON", exact=True).click()
        export_path = folder / "comparacao.json"
        download.value.save_as(export_path)
        comparison = json.loads(export_path.read_text())
        assert comparison["data"]["counts"]["modified"] == 1
        result.get_by_role("button", name="Revisada · p. 2").click()
        expect(page.get_by_role("dialog", name="Visualizador de evidência").get_by_label("Página 2 do PDF")).to_be_visible()
        page.keyboard.press("Escape")
        page.get_by_role("combobox", name="Tipo de alteração").select_option("added")
        expect(page.get_by_text("Nenhum parágrafo neste filtro.")).to_be_visible()

        page.get_by_role("button", name="Biblioteca", exact=True).click()
        page.get_by_role("button", name="Colar texto da tese", exact=True).click()
        page.get_by_label("Título", exact=True).fill("Versão colada")
        page.get_by_label("Texto", exact=True).fill(STYLE_SAMPLE)
        page.get_by_role("button", name="Adicionar à biblioteca").click()
        expect(page.get_by_text("Trecho adicionado à fila.", exact=True)).to_be_visible()
        page.get_by_role("button", name="Tutorial", exact=True).click()
        expect(page.get_by_role("heading", name="Tutorial", exact=True)).to_be_visible()
        expect(page.get_by_role("main").get_by_text("Risco de plágio", exact=True)).to_be_visible()
        legend = page.locator(".sidebar .analysis-legend")
        expect(legend.locator("dt")).to_have_text([
            "sustentada", "parcial", "contraditória", "não sustentada",
            "fora do escopo da fonte", "fonte não disponível", "sem atribuição", "indeterminada",
            "Risco de plágio", "Coincidência literal entre aspas",
        ])
        expect(legend.get_by_text("As fontes confirmam a afirmação.", exact=True)).to_be_visible()
        expect(page.get_by_role("navigation").get_by_text("Ferramentas", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Análise profunda", exact=True).click()
        expect(page.get_by_role("heading", name="Material a analisar", exact=True)).to_be_visible()
        expect(page.get_by_role("textbox", name="Pergunta", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Colar texto", exact=True).click()
        page.get_by_label("Título do texto", exact=True).fill("Análise local de estilo")
        page.get_by_label("Texto do material", exact=True).fill(STYLE_SAMPLE)
        page.get_by_label("Tipo do material").select_option("thesis")
        page.get_by_label("Idioma do material").select_option("pt")
        page.get_by_role("button", name="Iniciar análise", exact=True).click()
        expect(page.get_by_role("heading", name="Relatório de análise profunda")).to_be_visible(timeout=30_000)
        page.get_by_text("Sinais de escrita e estimativa estilística", exact=True).click(timeout=30_000)
        expect(page.get_by_text("Índice estilístico", exact=False)).to_be_visible()
        with page.expect_download() as pdf_download:
            page.get_by_role("button", name="PDF", exact=True).click()
        with pymupdf.open(pdf_download.value.path()) as exported:
            assert "Relatório de auditoria Thesys" in exported[0].get_text()
        with page.expect_download() as docx_download:
            page.get_by_role("button", name="DOCX", exact=True).click()
        with ZipFile(docx_download.value.path()) as exported:
            assert "Relatório de auditoria Thesys" in exported.read("word/document.xml").decode()
        page.get_by_role("button", name="Auditorias", exact=True).click()
        page.get_by_label("Filtrar por tipo de material").select_option("thesis")
        page.get_by_label("Filtrar por idioma").select_option("pt")
        expect(page.get_by_text("Análise local de estilo", exact=True)).to_be_visible()
        page.get_by_label("Filtrar por idioma").select_option("en")
        expect(page.get_by_text("Nenhuma análise corresponde aos filtros", exact=True)).to_be_visible()
        check_sections(page, after)
        page.get_by_role("button", name="Chat", exact=True).click()
        question_field = page.get_by_role("textbox", name="Pergunta", exact=True)
        sources = page.get_by_role("button", name=re.compile(r"^Material para análise"))
        source_field = page.get_by_role("textbox", name="Texto para análise", exact=True)
        expect(sources).to_have_attribute("aria-expanded", "false")
        sources.hover()
        expect(source_field).to_be_visible()
        source_field.hover()
        expect(sources).to_have_attribute("aria-expanded", "true")
        question_field.hover()
        expect(sources).to_have_attribute("aria-expanded", "false")
        sources.focus()
        sources.press("Enter")
        expect(source_field).to_be_visible()
        sources.press("Escape")
        expect(sources).to_have_attribute("aria-expanded", "false")
        source = ("O material descreve a metaloenzima experimental Cedrom. " * 60)[:3000]
        source = source.ljust(3000, ".")
        draft = "Texto já escrito na mensagem."
        question_field.fill(draft)
        question_field.press("End")
        paste(question_field, source)
        expect(source_field).to_have_value(source)
        expect(question_field).to_have_value(draft)
        paste(source_field, "a" * 30001)
        expect(page.get_by_role("alert")).to_contain_text("30.000 caracteres")
        expect(source_field).to_have_value(source)
        page.get_by_role("button", name="Adicionar texto", exact=True).click()
        expect(sources).to_have_attribute("aria-expanded", "false")
        expect(question_field).to_be_focused()
        sources.click()
        expect(source_field).to_have_value("")
        question_field.clear()
        paste(question_field, "x" * 30001)
        expect(page.get_by_text("O material excede 30.000 caracteres", exact=False)).to_be_visible()
        expect(question_field).to_have_value("")
        question = "Revise o material sobre a metaloenzima Cedrom."
        question_field.press_sequentially(question)
        expect(question_field).to_have_value(question)
        send = page.get_by_role("button", name="Enviar", exact=True)
        expect(send).to_be_enabled(timeout=90_000)
        question_field.press("Enter")
        expect(question_field).to_have_value("")
        expect(question_field).to_be_focused()
        expect(sources).to_have_attribute("aria-expanded", "false")
        expect(page.locator(".question")).to_have_text(question)
        expect(page.locator(".answer").first).to_contain_text("então não é possível conferi-lo", timeout=30_000)
        expect(page.get_by_role("heading", name="Fontes usadas")).to_have_count(0)
        expect(page.get_by_label("Recurso do chat")).to_have_count(0)
        question_field.hover()
        sources.hover()
        expect(source_field).to_have_value("")
        expect(page.get_by_role("region", name="Material para análise").get_by_text("Texto colado", exact=True)).to_be_visible()
        question_field.fill(question)
        question_field.press("Enter")
        expect(page.locator(".answer")).to_have_count(2, timeout=30_000)
        expect(page.locator(".answer").last).to_contain_text("então não é possível conferi-lo")
        sources.click()
        with page.expect_response(lambda response: response.request.method == "DELETE" and "/chat/sources/" in response.url) as removal:
            page.get_by_role("button", name="Remover Texto colado").click()
        assert removal.value.status == 204
        expect(page.get_by_text("Texto colado", exact=True)).to_have_count(0)
        if verify_crossref:
            page.get_by_role("button", name="Biblioteca", exact=True).click()
            page.get_by_role("group", name="Forma de importação").get_by_role("button", name="Arquivos PDF", exact=True).click()
            upload(page, "article", [article], 1)
            expect(page.locator(".entry").get_by_text(before.name, exact=True)).to_have_count(0)
            search = page.get_by_role("searchbox", name="Pesquisar por título ou nome do arquivo")
            search.fill("publico")
            expect(page.get_by_text("Consultar DOI no Crossref", exact=True)).to_be_visible()
            search.clear()
            page.get_by_text("Consultar DOI no Crossref", exact=True).click()
            assert page.get_by_text("Markus Aspelmeyer", exact=False).count() == 0
            page.get_by_role("button", name="Consultar registro", exact=True).click()
            expect(page.get_by_text("Markus Aspelmeyer", exact=False)).to_be_visible()
            page.get_by_role("button", name="Chat", exact=True).click()
            question_field = page.get_by_role("textbox", name="Pergunta", exact=True)
            send = page.get_by_role("button", name="Enviar", exact=True)
            expect(page.get_by_label("Idioma da resposta")).to_have_count(0)
            expect(send).to_be_disabled()
            first_line = "Qual artigo menciona Measured measurement?"
            second_line = "Confira o DOI 10.1038/nphys1170."
            question = f"{first_line}\n{second_line}"
            sent_questions = []

            def incomplete_answer(route):
                if route.request.method == "POST":
                    sent_questions.append(route.request.post_data_json)
                    route.fulfill(status=200, content_type="application/json", body='{"text":')
                else:
                    route.continue_()

            page.route("**/api/projects/*/chat", incomplete_answer)
            question_field.fill("  ")
            question_field.press("Enter")
            question_field.fill(first_line)
            question_field.press("End")
            question_field.press("Shift+Enter")
            expect(question_field).to_have_value(first_line + "\n")
            assert not sent_questions
            question_field.press("End")
            page.keyboard.insert_text(second_line)
            expect(question_field).to_have_value(question)
            question_field.press("Enter")
            expect(page.get_by_role("alert")).to_have_text("O chat recebeu uma resposta incompleta ou em formato inesperado.")
            assert sent_questions == [{"question": question}]
            expect(question_field).to_have_value(question)
            page.unroute("**/api/projects/*/chat", incomplete_answer)

            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/chat")) as answer:
                send.click()
            assert answer.value.status == 202 and answer.value.headers["content-type"].startswith("application/json")
            expect(page.get_by_role("alert")).to_have_count(0)
            expect(page.get_by_role("heading", name="Fontes usadas")).to_be_visible(timeout=30_000)
            page.get_by_role("button", name=re.compile(r"\[1\].*p\. 1")).click()
            expect(page.get_by_role("dialog", name="Visualizador de evidência").get_by_label("Página 1 do PDF")).to_be_visible()
            page.keyboard.press("Escape")
            expect(question_field).to_have_value("")
            for width, height in ((1280, 850), (390, 844)):
                page.set_viewport_size({"width": width, "height": height})
                composer = page.locator(".composer-box").bounding_box()
                assert composer and composer["y"] + composer["height"] <= height
                assert composer["width"] >= min(360, width - 24)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.set_viewport_size({"width": 1280, "height": 850})

        page.get_by_role("button", name="Novo chat", exact=True).click()
        expect(page.get_by_text("Como posso ajudar?", exact=True)).to_be_visible()
        page.get_by_role("button", name="Conversas anteriores", exact=True).click()
        page.locator(".chat-archive-list .run-row").first.click()
        expect(page.get_by_text("Disponível até", exact=False)).to_be_visible()
        expect(page.locator(".chat-archive .answer").first).to_contain_text("então não é possível conferi-lo")
        page.get_by_role("button", name="Todas as conversas", exact=True).click()
        expect(page.locator(".chat-archive-list .run-row")).to_have_count(1)
        page.get_by_role("button", name="Auditorias", exact=True).click()
        expect(page.get_by_role("heading", name="Histórico de análises", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Iniciar auditoria", exact=True)).to_have_count(0)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=str(folder / "auditoria-movel.png"))
        page.get_by_role("button", name="Configurações", exact=True).click()
        page.get_by_role("button", name="Excluir projeto", exact=True).click()
        confirmation = page.get_by_label("Token de acesso")
        delete = page.get_by_role("button", name="Confirmar exclusão", exact=True)
        confirmation.fill("token-incorreto")
        delete.click()
        expect(page.get_by_role("alert")).to_contain_text("token", ignore_case=True)
        expect(project_options.filter(has_text=title)).to_have_count(1)
        confirmation.fill(token)
        delete.click()
        expect(project_options).to_have_text(existing_projects)
        destination = existing_projects[0] if existing_projects else "Seu espaço de pesquisa"
        expect(page.get_by_role("heading", name=destination, exact=True)).to_be_visible()
        assert not errors, errors
        browser.close()
    print("Login, aparência, atalhos, biblioteca, comparação de versões, PDF.js, chat, arquivo, Análise profunda, seções, filtros e exclusão validados.")
    if verify_crossref:
        print("Consulta ao Crossref e recuperação local de evidência no chat validadas.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--chromium")
    parser.add_argument("--verify-crossref", action="store_true", help="Consulta um DOI público e recupera a evidência no chat sem enviar trechos ao modelo.")
    args = parser.parse_args()
    token = os.environ.get("THESYS_TEST_APP_TOKEN")
    if not token:
        parser.error("Set THESYS_TEST_APP_TOKEN for a dedicated test instance.")
    args.artifacts.mkdir(parents=True)
    check(args.url, token, args.artifacts, args.chromium, args.verify_crossref)


if __name__ == "__main__":
    main()

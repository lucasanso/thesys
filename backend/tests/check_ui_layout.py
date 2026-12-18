"""Check responsive Thesys layouts against controlled UI states in a real browser."""
import argparse
import re
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf
from playwright.sync_api import expect, sync_playwright

SIZES = [(320, 568), (390, 844), (625, 720), (626, 720), (768, 1024), (844, 390), (1024, 768), (1440, 900)]
LONG_NAME = 'ArtigoComUmaIdentificaçãoMuitoLongaSemEspaços' * 4 + '.pdf'
CLAIM = 'O estudo encontrou um aumento de 15% em relação ao valor inicial.'


def fixtures():
    docs = [
        {'id': key, 'kind': kind, 'format': 'pdf', 'name': name, 'status': state, 'metadata': {'language': 'pt', 'pages': 200}}
        for key, kind, name, state in [('thesis', 'thesis', LONG_NAME, 'ready'), ('v2', 'thesis', 'Segunda versão.pdf', 'ready'),
                                       ('article', 'article', 'Referencial teórico.pdf', 'ready'), ('failed', 'article', 'Pendente.pdf', 'failed')]
    ]
    source = {'document': 'article', 'name': LONG_NAME, 'page': 1, 'quote': 'O artigo informa um aumento de 7% na amostra.'}
    confidence = {'score': 72, 'level': 'moderada', 'method': 'calibrada-v1', 'factors': ['Citação literal localizada.']}
    common = {
        'claim': CLAIM, 'rationale': 'O artigo informa 7% para o mesmo desfecho.', 'quote': CLAIM,
        'location': {'document': 'thesis', 'page': 1}, 'assessment': 'análise assistida', 'severity': 'revisão',
        'citation': 'Silva, 2020', 'citation_status': 'localizada', 'evidence': [source], 'complementary': [],
        'needs_review': True, 'issue_types': ['divergência numérica'], 'missing_information': [],
        'confidence': confidence, 'recommendation': 'Confira o percentual.',
    }
    findings = [dict(common, claim_id='one', chapter='Resultados', verdict='contraditória',
                     citation_origin='herdada', citation_reason='Marcador anterior no mesmo parágrafo.',
                     numeric_comparison={'target': CLAIM, 'source': source['quote'], 'claimed': '15%', 'reported': '7%'}),
                dict(common, claim_id='two', chapter='Introdução', verdict='indeterminada', evidence=[],
                     extraction_status='localizacao_nao_confirmada', extraction_detail='Conferir extração de texto.', part=1)]
    scope = {'first': 1, 'last': 2, 'mode': 'deep', 'material_kind': 'thesis', 'language': 'pt'}
    report = {'id': 'report', 'document': 'thesis', 'status': 'completed', 'scope': scope, 'created': '2026-12-11T12:00:00',
              'model': 'fixture', 'corpus_size': 1, 'pages_processed': 2, 'pages_in_scope': 2, 'pending_review': 2,
              'next_part': 2, 'total': 2, 'articles': [source], 'results': findings,
              'metrics': {'iff': 0, 'coverage': 50, 'verified': 1, 'total': 2, 'counts': {'contraditória': 1, 'indeterminada': 1}},
              'usage': {'input': 1200, 'output': 300, 'calls': 4, 'unconfirmed_calls': 0, 'cost_usd': .001},
              'pilot': {'sample': 20, 'conclusive_reviewed': 18, 'ece_sample': 18, 'record': None,
                        'metrics': {'time_ratio': {'value': .85, 'target': .35, 'direction': 'max', 'passed': False}}}}
    return docs, report


def pdf_bytes():
    with pymupdf.open() as pdf:
        for item in range(2):
            pdf.new_page().insert_text((40, 70), f'{CLAIM} Página {item + 1}.')
        return pdf.tobytes()


def check_layout(page, view):
    problems = page.evaluate('''() => {
        const w = document.documentElement.clientWidth
        const problems = document.documentElement.scrollWidth > w + 1 ? ['rolagem horizontal na página'] : []
        for (const element of document.querySelectorAll('main input:not([type=checkbox]):not([type=radio]), main select, main textarea, main button, dialog[open] button')) {
            if (!element.getClientRects().length) continue
            const {left, right} = element.getBoundingClientRect()
            if (left < -1 || right > w + 1) problems.push(element.getAttribute('aria-label') || element.textContent.slice(0,50) || 'campo fora da tela')
        }
        for (const group of document.querySelectorAll('.library-filters, .revision-inputs, .thesis-card, .finding-controls')) {
            const controls = [...group.children].filter(child => child.getClientRects().length)
            for (let i = 1; i < controls.length; i++) {
                const a = controls[i - 1].getBoundingClientRect()
                const b = controls[i].getBoundingClientRect()
                const gap = Math.max(b.left - a.right, b.top - a.bottom)
                if (gap < 7) problems.push(`espaçamento insuficiente em ${group.className}`)
            }
        }
        for (const input of document.querySelectorAll('main .toggle > input')) {
            if (!input.getClientRects().length || !input.nextSibling) continue
            const range = document.createRange()
            range.selectNode(input.nextSibling)
            const line = range.getClientRects()[0]
            if (line && Math.abs(line.top - input.getBoundingClientRect().top) > 6) {
                problems.push('opção desalinhada com o rótulo')
            }
        }
        return problems
    }''')
    assert not problems, f'{view}, {page.viewport_size}: {problems}'


def check(url, chromium, artifacts=None, axe=None, firefox=False):
    docs, report = fixtures()
    pdf = pdf_bytes()
    api = {'/projects': [{'id': 'project', 'name': 'Pesquisa de ergonomia', 'consent': 1}], '/projects/project/documents': docs,
           '/projects/project/audits': [report], '/audits/report/results': report,
           '/projects/project/chat/sources': [], '/projects/project/chat/archive': [],
           '/projects/project/llm': {'configured': False, 'status': 'untested'},
           '/projects/project/analysis/documents/thesis/sections': {'pages': 200, 'sections': [
               {'id': 'intro', 'title': 'Introdução', 'ranges': [{'first': 1, 'last': 20}]},
               {'id': 'results', 'title': 'Resultados', 'ranges': [{'first': 100, 'last': 150}]}]}}
    findings = []
    with sync_playwright() as playwright:
        browser = playwright.firefox.launch() if firefox else playwright.chromium.launch(executable_path=chromium)
        for theme in ('light', 'dark'):
            for width, height in SIZES:
                context = browser.new_context(viewport={'width': width, 'height': height}, color_scheme=theme,
                                              has_touch=width <= 625, bypass_csp=bool(axe))
                page = context.new_page()
                page.set_default_timeout(5000)
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                fail_chat = [True]

                def answer(route):
                    path = urlsplit(route.request.url).path.removeprefix('/api')
                    if path.endswith('/file'):
                        return route.fulfill(body=pdf, content_type='application/pdf')
                    if path == '/projects/project/chat':
                        if fail_chat[0]:
                            fail_chat[0] = False
                            return route.fulfill(status=502, json={})
                        return route.fulfill(json=[], headers={'X-Thesys-Chat-Session': 'fixture-session'})
                    route.fulfill(json=api.get(path, {}))

                page.route('**/api/**', answer)
                page.add_init_script("sessionStorage.setItem('thesys-token', 'ui-fixture')")
                page.goto(url)
                if axe and width in (320, 1440):
                    page.add_script_tag(path=str(axe))

                def switch(name):
                    page.get_by_role('button', name=name, exact=True).click()

                def verify(name):
                    check_layout(page, name)
                    if axe and width in (320, 1440):
                        found = page.evaluate("""async () => (await axe.run({runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa']}})).violations
                          .map(({id,nodes}) => ({id, targets: nodes.map(node=>node.target)}))""")
                        findings.extend((theme, width, name, item) for item in found)
                    if artifacts and width in (320, 1440):
                        page.screenshot(path=artifacts / f'{name}-{theme}-{width}.png', animations='disabled')

                expect(page.get_by_role('heading', name='Pesquisa de ergonomia')).to_be_visible()
                page.keyboard.press('Tab')
                expect(page.get_by_role('link', name='Pular para o conteúdo')).to_be_focused()
                page.keyboard.press('Enter')
                expect(page.get_by_role('main')).to_be_focused()
                verify('visao-geral')
                switch('Biblioteca')
                search = page.get_by_role('searchbox')
                search.fill('referencial teorico')
                expect(page.get_by_text('1 de 2 artigos')).to_be_visible()
                switch('Limpar filtros')
                expect(search).to_have_value('')
                expect(search).to_be_focused()
                verify('biblioteca')
                switch('Comparar versões')
                verify('comparacao')
                switch('Análise profunda')
                switch('Colar texto')
                page.get_by_label('Texto do material').fill(CLAIM)
                verify('material')
                switch('Seções da tese')
                page.get_by_label('PDF da tese').select_option('thesis')
                expect(page.get_by_label('Nome da seção')).to_have_count(2)
                page.get_by_label('PDF da tese').select_option('thesis')
                expect(page.get_by_label('Nome da seção')).to_have_count(2)
                verify('secoes')
                switch('Abrir PDF')
                dialog = page.get_by_role('dialog')
                expect(dialog.get_by_label('Página 1 do PDF')).to_be_visible()
                verify('pdf')
                dialog.get_by_role('button', name='Próxima página').click()
                expect(dialog.get_by_label('Página 2 do PDF')).to_be_visible()
                page.keyboard.press('Escape')
                expect(dialog).to_have_count(0)
                switch('Material inteiro')
                expect(page.get_by_label('Texto do material')).to_have_value(CLAIM)
                switch('Auditorias')
                page.get_by_label('Filtrar por tipo de material').select_option('thesis')
                verify('auditorias')
                page.locator('.run-row').click()
                origin_filter = page.get_by_label('Filtrar por origem da fonte')
                origin_filter.select_option('herdada')
                expect(page.locator('.finding')).to_have_count(1)
                expect(page.get_by_text('Marcador anterior no mesmo parágrafo.')).to_be_visible()
                expect(page.get_by_role('button', name='PDF anotado', exact=True)).to_be_visible()
                origin_filter.select_option('inferida_rag')
                expect(page.get_by_text('Nenhuma afirmação neste filtro')).to_be_visible()
                origin_filter.select_option('')
                page.get_by_text('Medições do piloto', exact=True).click()
                page.get_by_text('Registrar revisão humana', exact=True).first.click()
                expect(page.get_by_text('índice calibrado', exact=False).first).to_be_visible()
                verify('relatorio')
                page.get_by_label('Esconder pendências técnicas').check()
                expect(page.get_by_text('Conferir extração de texto.', exact=False)).to_have_count(0)
                switch('Chat')
                expect(page.get_by_role('alert')).to_contain_text('HTTP 502')
                switch('Tentar carregar a conversa')
                expect(page.get_by_text('Como posso ajudar?')).to_be_visible()
                menu = page.get_by_role('button', name='Material para análise', exact=True)
                if width <= 625:
                    menu.tap()
                else:
                    menu.click()
                expect(page.get_by_label('Texto para análise')).to_be_visible()
                verify('chat-fontes')
                switch('Fechar material para análise')
                expect(page.get_by_role('button', name='Material para análise', exact=True)).to_be_focused()
                expect(page.get_by_label('Texto para análise')).to_have_count(0)
                switch('Conversas anteriores')
                expect(page.get_by_text('Nenhuma conversa arquivada.')).to_be_visible()
                verify('chat-arquivo')
                switch('Tutorial')
                verify('tutorial')
                switch('Configurações')
                verify('configuracoes')
                assert not errors, (theme, width, errors)
                print(f'{theme} {width}×{height}: 12 estados validados')
                context.close()
        browser.close()
    assert not findings, findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    browsers = parser.add_mutually_exclusive_group()
    browsers.add_argument('--chromium')
    browsers.add_argument('--firefox', action='store_true', help='Usa o Firefox instalado pelo Playwright.')
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--axe', type=Path, help='Caminho para axe.min.js para verificar WCAG no navegador.')
    args = parser.parse_args()
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
    check(args.url, args.chromium, args.artifacts, args.axe, args.firefox)


if __name__ == '__main__':
    main()

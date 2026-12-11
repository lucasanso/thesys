import io
from html import escape

import pymupdf
from docx import Document


def report_sections(report):
    yield 1, "Relatório de auditoria Thesys"
    yield 0, f"Páginas processadas: {report['pages_processed']} de {report['pages_in_scope']}"
    yield 0, f"Modelo: {report.get('model') or 'análise local'}"
    for verdict, count in report['metrics']['counts'].items():
        if count:
            yield 0, f"{verdict.capitalize()}: {count}"
    chapters = {}
    for row in report['results']:
        chapters.setdefault(row.get('chapter', 'Sem seção definida'), []).append(row)
    for chapter, findings in chapters.items():
        yield 2, chapter
        for row in findings:
            location = row.get('location', {})
            yield 3, f"Página {location.get('page', '—')} · {row['verdict']}"
            for title, key in (("Afirmação", "claim"), ("Justificativa", "rationale"), ("Sugestão de revisão", "recommendation"),
                               ("Diagnóstico técnico", "extraction_detail")):
                if row.get(key):
                    yield 0, f"{title}: {row[key]}"
            if row.get('quote') and row['quote'] != row['claim']:
                yield 0, f"Trecho original: {row['quote']}"
            for source in row['evidence']:
                yield 0, f"{source['name']} · p. {source['page']}: {source['quote']}"
            if row['review']:
                yield 0, f"Revisão humana ({row['review']['verdict']}): {row['review']['note']}"


def render_report(report, format):
    out = io.BytesIO()
    if format == 'docx':
        document = Document()
        for level, text in report_sections(report):
            if level:
                document.add_heading(text, level)
            else:
                document.add_paragraph(text)
        document.save(out)
        return out.getvalue(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'

    content = []
    for level, text in report_sections(report):
        tag = f'h{level}' if level else 'p'
        safe = escape(text).replace('\n', '<br>')
        content.append(f'<{tag}>{safe}</{tag}>')
    story = pymupdf.Story(''.join(content), user_css='body {font-family: sans-serif; font-size: 10pt; line-height: 1.35}'
                                                  'h1, h2, h3 {color: #244A53} p {margin: 0 0 7pt}')
    paper = pymupdf.paper_rect('a4')
    page = paper + (44, 42, -44, -42)
    writer = pymupdf.DocumentWriter(out)
    story.write(writer, lambda *_: (paper, page, None))
    writer.close()
    return out.getvalue(), 'application/pdf'

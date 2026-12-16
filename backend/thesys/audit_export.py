import io
from collections import defaultdict
from html import escape

import pymupdf
from docx import Document

from .citations import CITATION_ORIGINS
from .pdf_highlight import positioned_words, span_rectangles


def attribution_lines(row):
    origin = row.get("citation_origin")
    if origin not in CITATION_ORIGINS:
        return
    yield f"Origem da fonte: {CITATION_ORIGINS[origin]} ({origin})"
    if label := row.get("citation") or row.get("citation_mention"):
        location = row.get("citation_location")
        yield label if not location else f"{label} · marcador na página {location['page']}"
    if reason := row.get("citation_reason"):
        yield reason


def render_annotated_pdf(path, pages, results):
    findings = defaultdict(list)
    for row in results:
        location = row.get("location", {})
        if row.get("citation_origin") and location.get("page"):
            findings[location["page"]].append(row)
    with pymupdf.open(path) as pdf:
        for number, rows in findings.items():
            if not 1 <= number <= len(pdf):
                continue
            page = pdf[number - 1]
            words = positioned_words(page, pages.get(number, ""))
            for index, row in enumerate(rows):
                location = row["location"]
                first, last = location.get("start"), location.get("end")
                boxes = span_rectangles(words, first, last) if first is not None and last is not None else []
                lines = [row["claim"], *attribution_lines(row), row["rationale"]]
                lines.extend(f"{item['name']} · p. {item['page']}" for item in row.get("evidence", []))
                if boxes:
                    annot = page.add_highlight_annot(boxes)
                else:
                    lines.append("Posição exata do trecho indisponível nesta página.")
                    annot = page.add_text_annot((12, 12 + index * 20 % max(20, int(page.rect.height) - 36)), "")
                annot.set_info(title="Thesys", subject=row["verdict"], content="\n".join(lines))
                annot.update()
        return pdf.tobytes(garbage=3, deflate=True)


def report_sections(report):
    yield 1, "Relatório de auditoria Thesys"
    yield 0, f"Páginas processadas: {report['pages_processed']} de {report['pages_in_scope']}"
    yield 0, f"Modelo: {report.get('model') or 'análise local'}"
    if profile := report.get("scope", {}).get("profile"):
        yield 0, f"Modo de execução: {profile}"
    if overlaps := report.get("literal_check"):
        yield 2, "Coincidências literais"
        yield 0, "Uma coincidência textual é um indício que exige avaliação humana."
        for item in overlaps.get("excluded", []):
            yield 0, f"{item['name']} foi excluído da comparação ({item['reason']})."
        seen = defaultdict(list)
        for overlap in overlaps.get("matches", []):
            seen[overlap["source"]["name"]].append(overlap)
        for title, matches in seen.items():
            yield 3, title
            for match in matches:
                page = match.get("location", {}).get("page", "—")
                label = "Risco de plágio" if match.get("risk") else "Coincidência literal"
                portion = f" · {match['coverage']}% do parágrafo" if "coverage" in match else ""
                yield 0, f"{label} · p. {page} · {match['words']} palavras{portion}"
                yield 0, match["excerpt"]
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
            for line in attribution_lines(row):
                yield 0, line
            if row.get('quote') and row['quote'] != row['claim']:
                yield 0, f"Trecho original: {row['quote']}"
            for source in row['evidence']:
                yield 0, f"{source['name']} · p. {source['page']}: {source['quote']}"
            if alternative := row.get("alternative_support"):
                yield 0, f"Sustentação alternativa ({alternative['verdict']}): {alternative['citation_reason']}"
                for source in alternative["evidence"]:
                    yield 0, f"{source['name']} · p. {source['page']}: {source['quote']}"
            if row.get("official_url"):
                yield 0, row["official_url"]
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

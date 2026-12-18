"""Entry point for the resource-limited PDF extraction process."""
import html
import json
import os
import re
import resource
import sys
import unicodedata
import xml.etree.ElementTree as ET
from statistics import median
from urllib.parse import urlsplit

import pymupdf

from . import layout_gpu
from .citations import printed_byline

from .ocr_contract import MAX_IMAGE_BYTES, MAX_OCR_TEXT, MIN_OCR_CONFIDENCE, ROCM_OCR_FAILED

DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
PUBLICATION = re.compile(r"(?i)\b(?:publicad[oa]s?|published|publicação|publication date|version of record)\b")
EDITORIAL = re.compile(r"(?i)\b(?:recebid[oa]s?|received|submitted|submissão|aceit[oa]s?|accepted|revised|revisão|copyright)\b|©")
JOURNAL = re.compile(r"(?i)\b(?:vol(?:ume)?\.?\s*\d|issue\s*\d|revista|journal|issn|pp\.\s*\d)")
NAME = re.compile(r"^[A-ZÀ-ÖØ-Þ][\w.'’\-]+(?:\s+(?:(?:de|da|do|dos|das|van|der|von)\s+)*[A-ZÀ-ÖØ-Þ][\w.'’\-]+){1,5}$")
CAPTION = re.compile(r"(?im)^\s*(?:(?:tabela|table|quadro)\s+\d+|(?:figura|figure|fig\.)\s*\d+)\b")


JUNK_TITLE = re.compile(r"(?i)^(?:microsoft (?:word|powerpoint)|untitled|sem t[ií]tulo|contents lists available|apresenta[cç][aã]o do powerpoint|doi\b)"
                        r"|\.(?:indd|docx?|pdf|tex|qxd)\b|\+\+|\d\.\.\d|^\S*_\S*$")
ROLE = re.compile(r"(?i)^\W*(?:edited by|reviewed by|correspond\w*|citation|academic editor|handling editor|editor)\b")
NOT_PERSON = re.compile(r"(?i)\b(?:universi\w*|department|departamento|institut\w*|laborat\w+|hospital|school|faculdade|faculty"
                        r"|college|cent(?:er|re|ro)|research|review|study|studies|open access|of|the|in|for|with|from|on|to"
                        r"|em|para|com|sobre|y|del|las|los)\b|[:?!@]|https?:|\.com\b")
ISSUE = re.compile(r"\b((?:19|20)\d{2})\s*[;,]\s*\d+\s*(?:\(\s*[\w\s.]+\))?\s*[:(]|\(((?:19|20)\d{2})\)\s*\d+\s*[:(]")
# Words of front-matter labels, journal names and headings that a person's name does not contain.
# Generic front-matter vocabulary (article types, publication labels, organizations) that is never part of a
# person's name. It is deliberately independent of any research field.
HEADER_WORDS = frozenset("""artigo artículo original article articles review reviews revisão revisión published publicado
    publicada editor editorial señor association associação asociación society sociedade sociedad journal revista
    public pública access acesso manuscript author authors autores autor type research pesquisa report relato case
    caso letter carta brief communication comunicação position statement systematic sistemática edição suplementar
    supplement foundation trust international internacional national nacional proceedings conference congress
    congresso abstract resumo chapter capítulo thesis tese dissertação volume issue número
    creative commons license licence attribution recommended citation""".split())
PARTICLE = frozenset("de da do dos das del la le van der von e y".split())
SUFFIX = re.compile(r"(?<=[a-zà-ÿ])(?:I{1,3}|IV|VI{0,3}|ID)\b|,?\s+\b(?:PhD|MD|MSc|MS|MPH|BSc|BA|RN|Jr)\b\.?"
                    r"|(?:^|(?<=[\s;,]))[A-G]{2,7}(?=\s)")


AFFILIATION = re.compile(r"(?i)universi|institut|depart|hospital|school|facul|college|cent(?:er|re|ro)\b|@|orcid"
                         r"|^\W*(?:[\d¹²³⁴⁵⁶⁷⁸⁹]+|[a-z])\s|received|recebid|submitted|accepted|aceit")


def masthead(line, front):
    """The journal's name repeated in a citation line of the header ("Journal 12 (2020) 1-9"), not a byline."""
    return len(line) >= 6 and any(line in other and other != line and (ISSUE.search(other) or DOI.search(other)
                                  or JOURNAL.search(other)) for other in front)


def byline(line):
    """Return the person names on a byline, or [] when the line is not one."""
    line = re.sub(r"[  -​\t]+", " ", line)
    line = re.sub(r"(?<=[^\W\d_])[!?’'“”\"]+(?=\s*(?:,|$))", "", line)
    line = re.sub(r"\s*(?:&|\band)\s*$", "", line)
    if NOT_PERSON.search(line) or EDITORIAL.search(line) or JOURNAL.search(line) or DOI.search(line):
        return []
    line = re.sub(r"(?<=[^\W\d_]{2})\s+[a-z](?:\s*,\s*[a-z])*(?:\s*,)?\s*[*⁎†‡]*(?=\s*,|\s*$)", "", line)
    line = SUFFIX.sub("", line)
    line = re.sub(r"(?<=[^\W\d_])[\d*⁎†‡§#]+", "", line)
    line = re.sub(r"(?<![\w.])[\d*⁎†‡§#]+(?:[,–-]\d+)*(?![\w.])", "", line)
    pieces = [" ".join(item.split()) for item in re.split(r"\s*,\s*(?:and|e|&)\s+|\s*[;,•·|]\s*|\s+(?:and|e|&)\s+", line)]
    pieces = [item for item in pieces if item]
    if not pieces or not all(NAME.fullmatch(item) for item in pieces):
        return []
    words = [word.casefold() for item in pieces for word in item.split()]
    if line.isupper() and any(len(item.split()) > 4 for item in pieces):
        return []
    if any(word.strip(".") in HEADER_WORDS for word in words) or any(item.split()[0].casefold() in PARTICLE for item in pieces):
        return []
    return pieces


COVER_PAGE = re.compile(r"(?i)see discussions, stats,? and author profiles|researchgate\.net/publication|"
                        r"\bCITATIONS\s+\d+\s+READS\b|\bREADS\s+\d+\b[^\n]*\bauthors?\b|has created a COVID-19 resource cent")


def article_metadata(raw, first):
    lines = [line.strip() for line in first[:2200].splitlines() if line.strip()]
    front = []
    for line in lines:
        if re.match(r"(?i)^(?:abstract|resumo|introduction|introdução|references|referências)\b", line):
            break
        front.append(line)
    embedded_title = (raw.get("title") or "").strip()
    title = "" if JUNK_TITLE.search(embedded_title) or JOURNAL.search(embedded_title) else embedded_title
    # A byline is a run of lines with only person names; names under an editor or reviewer heading are skipped.
    runs, current, role = [], None, False
    for index, line in enumerate(front):
        names = [] if title and line in title or masthead(line, front) else byline(line)
        if ROLE.match(line):
            role, current = True, None
        elif names and not role:
            if current is None:
                current = {"start": index, "names": []}
                runs.append(current)
            current["names"].extend(names)
            current["end"] = index
        else:
            current = None
            if not names:
                role = False
    # One name alone is a byline only when an affiliation or the editorial history follows it.
    runs = [run for run in runs if len(run["names"]) > 1 or run["end"] + 1 < len(front) and AFFILIATION.search(front[run["end"] + 1])]
    if not title:
        start = runs[0]["start"] if runs else len(front)
        block = []
        for line in reversed(front[:start]):
            if JOURNAL.search(line) or DOI.search(line) or EDITORIAL.search(line) or PUBLICATION.search(line) \
                    or ROLE.match(line) or line.isupper() and len(block) == 0 and len(line) < 25 or len(block) == 3 \
                    or all(word.casefold().strip(".:") in HEADER_WORDS for word in line.split()):
                break
            block.insert(0, line)
        title = " ".join(block) if runs and block else ""
    if not title:
        title = next((line for line in front if len(line) > 12 and not JOURNAL.search(line) and not DOI.search(line)
                      and not EDITORIAL.search(line) and not ROLE.match(line)), "")
    after_title = [run for run in runs if title and any(line in title for line in front[:run["start"]])]
    chosen = (after_title or runs)[:1]
    names = chosen[0]["names"] if chosen and (len(chosen[0]["names"]) > 1 or after_title) else []
    if printed := printed_byline(first):
        names = printed.split("; ")
    candidates = [[], [], []]
    for line in front:
        issue = ISSUE.search(line)
        if issue:
            candidates[0].append(int(issue[1] or issue[2]))
        if EDITORIAL.search(line) and not PUBLICATION.search(line):
            continue
        publication = PUBLICATION.search(line)
        years = {int(year) for year in YEAR.findall(line[publication.end():] if publication else line)}
        if years and (publication or JOURNAL.search(line)) and len(years) == 1:
            candidates[1 if publication else 2].extend(years)
    years = next((set(group) for group in candidates if group), set())
    cited_years = sorted({year for group in candidates[:2] for year in group})
    header_doi = DOI.search("\n".join(front))
    embedded = (raw.get("author") or "").strip()
    # The file's author is often a computer or an editor's login ("Compaq", "petere"): it must be printed on the page.
    embedded = embedded if any(len(squeeze(word)) >= 3 and squeeze(word) in squeeze(first) for word in embedded.split()) else ""
    embedded = embedded if embedded and not re.search(r"(?i)^(?:unknown|autor|author|admin|microsoft word|desconhecido)$", embedded) else ""
    return {"title": title[:350], "authors": ("; ".join(names) or embedded)[:350],
            "doi": header_doi[0].rstrip(".,;)") if header_doi else None,
            "year": next(iter(years)) if len(years) == 1 else None,
            **({"years": cited_years} if len(cited_years) > 1 else {})}


MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# "Prev Med. 2025 March ; 192: 108240", "npj Health Systems | (2025) 2:3": the line that cites the article itself.
SELF_CITATION = re.compile(r"(?im)^.{3,80}?(?:\.\s*|\|\s*\()((?:19|20)\d{2})(?:\)\s*\d+\s*:|\s+" + MONTH + r"\b[^\n;]{0,12};)")
RELEASED = re.compile(r"(?i)(?:published(?:\s+online)?|publicad[oa]|available online|©|copyright)[^\n]{0,40}?\b((?:19|20)\d{2})\b")
ACCEPTED = re.compile(r"(?i)\b(?:accepted|aceito|aprovado)\b[^\n]{0,30}?\b((?:19|20)\d{2})\b")


def printed_year(text):
    """Publication year from the citation line, the publication or copyright notice or, last, the acceptance date."""
    for pattern in (SELF_CITATION, RELEASED, ACCEPTED):
        years = {int(year) for year in pattern.findall(text[:6200])}
        if len(years) == 1:
            return years.pop()
    return None


def headline(page):
    """The title as printed: the largest text in the upper part of the first page, with its wrapped lines."""
    lines = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
        for line in block.get("lines", ()):
            spans = [span for span in line["spans"] if span["text"].strip() and not span["flags"] & 1]
            if not spans or line["bbox"][1] > page.rect.height * .7 or abs(line["dir"][1]) > .1:
                continue
            size = max(span["size"] for span in spans)
            # Smaller marks on the same line are footnote calls.
            text = "".join(span["text"] for span in line["spans"] if not span["flags"] & 1 and span["size"] > size * .7)
            lines.append((round(size, 1), line["bbox"], " ".join(text.split())))
    body = sorted(size for size, _, text in lines for _ in range(len(text)))
    if not body:
        return ""
    body = body[len(body) // 2]
    for size in sorted({size for size, _, _ in lines if size > body * 1.15}, reverse=True):
        group = []
        for other, box, text in sorted((line for line in lines if abs(line[0] - size) <= .6), key=lambda line: (line[1][1], line[1][0])):
            if group and box[1] - group[-1][0][3] > size * 1.5:
                break
            group.append((box, text))
        title = ""
        for _, text in group:
            title += ("" if not title or re.search(r"\w[-‐]$", title) else " ") + text
        if (len(title) >= 25 and len(title.split()) >= 4 and len(title) <= 350 and not JUNK_TITLE.search(title)
                and not JOURNAL.search(" ".join(title.split()[:6])) and not DOI.search(title) and not byline(title)):
            return title
    return ""


CREDENTIAL = re.compile(r"(?:[A-Z]{1,3}[a-z]{0,3}){1,3}(?:\([A-Za-z]+\))?|[A-Z][a-z]?\.(?:[A-Z][a-z]*\.)+")


def typeset_byline(page, title):
    """Names printed right below the title. Superscripts, which glue affiliation letters to surnames, are left out."""
    wanted, rows, under = squeeze(title), [], None
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
        for line in block.get("lines", ()):
            spans = [span for span in line["spans"] if span["text"].strip()]
            if not spans:
                continue
            size = max(span["size"] for span in spans)
            text = " ".join("".join(span["text"] for span in line["spans"]
                                    if not span["flags"] & 1 and span["size"] > size * .7).split())
            if len(squeeze(text)) >= 2 and squeeze(text) in wanted and not rows:
                under = line["bbox"]
            elif under and line["bbox"][1] >= under[1]:
                rows.append((round(line["bbox"][1]), line["bbox"][0], size, text))
    names, expected = [], None
    for _, _, size, text in rows[:24]:
        if re.match(r"(?i)\W*(?:abstract|resumo|background|keywords|introdu)", text):
            break
        if expected and abs(size - expected) > .6:
            continue  # affiliations and identifiers between the names of a list, one author per line
        found = []
        for piece in re.split(r"\s*[,;•·|]\s*|\s+(?:and|e|y|&)\s+|^(?:and|e|y|&)\s+", re.sub(r"[*⁎†‡§¶#\u200b-\u200d]+", " ", text)):
            piece = " ".join(piece.split())
            if not piece or CREDENTIAL.fullmatch(piece) and len(piece.split()) == 1:
                continue
            if not byline(piece):
                break
            found.extend(byline(piece))
        else:
            names.extend(found)
            expected = expected or (size if found else None)
            continue
        if names or len(rows) and not expected and len(text) > 60:
            break
    return list(dict.fromkeys(names))


def squeeze(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in value if c.isalnum())


def pdf_metadata(pdf, first, number=0):
    """Supplement the printed byline with the typeset title and the bibliographic XMP embedded in this PDF."""
    result = article_metadata({**(pdf.metadata or {}), "title": html.unescape((pdf.metadata or {}).get("title") or "")}, first)
    printed = headline(pdf[number])
    if printed and squeeze(printed) != squeeze(result["title"]):
        # Reading the byline again with the right title keeps title lines from being taken for names.
        result = article_metadata({**(pdf.metadata or {}), "title": printed}, first)
        result["title"] = printed
    if names := typeset_byline(pdf[number], result["title"]):
        result["authors"] = "; ".join(names)[:350]
    if not result["year"]:
        result["year"] = printed_year(first)
    return embedded_metadata(pdf, first, result)


def embedded_metadata(pdf, first, result):
    try:
        packet = pdf.get_xml_metadata()
        if not packet or len(packet) > 500_000 or "<!DOCTYPE" in packet.upper():
            return result
        root = ET.fromstring(packet)
    except (ET.ParseError, ValueError, RuntimeError):
        return result
    ns = {"dc": "http://purl.org/dc/elements/1.1/",
          "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#"}

    page = squeeze(first[:8000])
    for item in root.findall(".//dc:title//rdf:li", ns):
        title = " ".join(html.unescape(item.text or "").split())
        if len(title) >= 16 and not JUNK_TITLE.search(title) and squeeze(title) in page \
                and squeeze(title) not in squeeze(result["title"]):
            result["title"] = title[:350]
            break
    creators = [(item.text or "").strip() for item in root.findall(".//dc:creator//rdf:li", ns)]
    if creators and 2 <= len(creators[0].split()) <= 8:
        first_name = re.findall(r"[^\W\d_]+", creators[0])
        if first_name and all(squeeze(w) in page for w in first_name if len(w) >= 3) and any(len(w)>=3 for w in first_name):
            result["authors"] = html.unescape("; ".join(filter(None, creators)))[:350]
    return result


def layout_features(page, blocks):
    """Record PDF layout hints with offsets into the unchanged, page-indexed text."""
    dictionary = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    rich_blocks = {block["number"]: block for block in dictionary["blocks"] if block["type"] == 0}
    sizes = [span["size"] for block in rich_blocks.values() for line in block["lines"] for span in line["spans"]
             if len(span["text"].strip()) >= 15]
    if not sizes:
        return {}
    body_size = median(sizes)
    markers, notes, headings, captions, quotes, margins = [], [], [], [], [], []
    body_margin = median(block[0] for block in blocks if block[6] == 0)

    offset = 0
    for block in blocks:
        if block[6] != 0:
            continue
        text = block[4].strip()
        rich = rich_blocks.get(block[5], {})
        spans = [span for line in rich.get("lines", []) for span in line["spans"]]
        footnote = re.match(r"^(\d{1,3})[.)\s]+", text) if block[1] >= page.rect.y0 + page.rect.height * .72 else None
        if footnote and spans and median(span["size"] for span in spans) <= body_size * .9:
            notes.append({"number": int(footnote[1]), "start": offset, "end": offset + len(text), "text": text[footnote.end():]})
        else:
            cursor = 0
            for index, span in enumerate(spans):
                value = span["text"].strip()
                position = text.find(value, cursor)
                if not value or position < 0:
                    continue
                cursor = position + len(value)
                previous_span = spans[index - 1] if index else None
                raised = previous_span and span["size"] <= previous_span["size"] * .85 and (
                    previous_span["size"] * .19 < previous_span["origin"][1] - span["origin"][1] < previous_span["size"] * .8
                    and abs(previous_span["bbox"][2] - span["origin"][0]) <= previous_span["size"])
                if (span["flags"] & pymupdf.TEXT_FONT_SUPERSCRIPT or raised) and re.fullmatch(r"\d{1,3}(?:[,–-]\d{1,3})*", value):
                    markers.append({"start": offset + position, "end": offset + cursor, "value": value})
            if (len(text) < 110 and "\n" not in text and not text.endswith((".", "!", "?"))
                    and spans and all(span["flags"] & pymupdf.TEXT_FONT_BOLD for span in spans)
                    and median(span["size"] for span in spans) >= body_size * 1.08):
                headings.append({"start": offset, "title": text})
        if (spans and len(text.split()) >= 15 and block[0] - body_margin >= 24
                and median(span["size"] for span in spans) <= body_size * .92):
            quotes.append({"start": offset, "end": offset + len(text)})
        if block[3] < page.rect.y0 + page.rect.height * .07 or block[1] > page.rect.y0 + page.rect.height * .94:
            margins.append({"start": offset, "end": offset + len(text)})
        if CAPTION.match(text):
            captions.append({"start": offset, "end": offset + len(text), "text": text[:600], "bbox": block[:4]})
        offset += len(text) + 2
    tables = []
    if any(re.match(r"(?i)\s*(?:tabela|table|quadro)\b", item["text"]) for item in captions):
        found = page.find_tables()  # None when the layout model fails, as it does on pages it runs out of memory for
        for table in (found.tables if found else [])[:12]:
            matches = [(item["start"], item["end"]) for item in captions
                       if abs(item["bbox"][3] - table.bbox[1]) <= 140]
            if matches:
                rows = [" | ".join(" ".join(cell.split()) if cell else "" for cell in row) for row in table.extract()]
                tables.append({"start": matches[0][0], "end": matches[0][1], "text": "\n".join(rows)[:2400]})
    return {"superscripts": markers, "footnotes": notes, "headings": headings, "tables": tables, "quotes": quotes, "margins": margins,
            "captions": [{key: value for key, value in item.items() if key != "bbox"} for item in captions]}


def garbled(text):
    """Detect text layers with broken font encodings, which extract as replacement or private-use characters."""
    visible = [char for char in text if not char.isspace()]
    if len(visible) < 200:
        return False
    broken = sum(char == "\ufffd" or "\ue000" <= char <= "\uf8ff" or ord(char) < 32 for char in visible)
    letters = sum(char.isalpha() for char in visible)
    return broken / len(visible) > .05 or letters / len(visible) < .45


class RocmOcrError(Exception):
    pass


def read_rocm(page, address):
    import httpx

    zoom = min(180 / 72, 2499 / max(page.rect.width, page.rect.height))
    image = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB, alpha=False).tobytes("png")
    if len(image) > MAX_IMAGE_BYTES:
        raise RocmOcrError("Página acima do limite de imagem.")

    try:
        payload = bytearray()
        with httpx.stream("POST", address + "/recognize", content=image, headers={"Content-Type": "image/png"},
                          timeout=90, trust_env=False) as result:
            result.raise_for_status()
            for chunk in result.iter_bytes():
                payload.extend(chunk)
                if len(payload) > 1_048_576:
                    raise ValueError("Resposta de OCR muito longa.")
        response = json.loads(payload)
        text, confidence = response["text"], response["confidence"]
        if (not isinstance(text, str) or len(text) > MAX_OCR_TEXT or type(confidence) not in {int, float}
                or not 0 <= confidence <= 1):
            raise ValueError("Resultado de OCR inválido.")
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as failure:
        raise RocmOcrError("O serviço de OCR AMD não respondeu corretamente.") from failure
    return text.strip(), confidence


def extract(path):
    rocm_url = os.environ.get("OCR_ROCM_URL", "").strip().rstrip("/")
    if rocm_url:
        address = urlsplit(rocm_url)
        if (address.scheme != "http" or address.hostname not in {"ocr-rocm", "127.0.0.1", "::1", "localhost"}
                or address.username is not None or address.path or address.query or address.fragment):
            raise RocmOcrError("Informe o endereço privado do serviço ROCm.")
    cpu_ocr = os.environ.get("OCR_ENABLED") == "1"
    with pymupdf.open(path) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or not 0 < len(pdf) <= 1500:
            raise ValueError("PDF protegido, inválido ou acima de 1500 páginas.")
        pages = []
        ocr_pages = []
        total_chars = 0
        for index, page in enumerate(pdf, 1):
            blocks = page.get_text("blocks", sort=True)
            text = "\n\n".join(block[4].strip() for block in blocks if block[6] == 0)
            original_chars = len("".join(text.split()))
            broken_layer = garbled(text)
            review = original_chars < 40 or broken_layer
            if review and rocm_url:
                recognized, confidence = read_rocm(page, rocm_url)
                recognized_chars = len("".join(recognized.split()))
                if recognized_chars and (broken_layer or recognized_chars > original_chars) and not garbled(recognized):
                    text = recognized
                    ocr_pages.append(index)
                    review = recognized_chars < 40 or confidence < MIN_OCR_CONFIDENCE
            elif review and cpu_ocr:
                try:
                    recognized = page.get_text(textpage=page.get_textpage_ocr(language="por+eng", dpi=220, full=True))
                except RuntimeError:
                    recognized = ""
                if len("".join(recognized.split())) >= 40 and not garbled(recognized):
                    text, review = recognized, False
                    ocr_pages.append(index)
            total_chars += len(text)
            if len(text) > MAX_OCR_TEXT or total_chars > 12_000_000:
                raise ValueError("PDF excede o limite de texto extraído.")
            label = page.get_label()
            pages.append({"number": index, "text": text, "review": review, "printed": label or None,
                          "features": {} if review or index in ocr_pages else layout_features(page, blocks)})

        # A repository cover page (ResearchGate) is not the article: its "title" is a download counter.
        front = next((index for index, page in enumerate(pages[:2]) if not COVER_PAGE.search(page["text"][:3000])), 0)
        first = pages[front]["text"]
        metadata = {**pdf_metadata(pdf, first, front), "pages": len(pages),
                    "review_pages": [p["number"] for p in pages if p["review"]], "ocr_pages": ocr_pages}
        if ocr_pages:
            metadata["ocr_engine"] = "rocm" if rocm_url else "tesseract"
        return {"metadata": metadata, "pages": pages}


if __name__ == "__main__":
    # Address space, not resident memory. The ROCm build of ONNX Runtime reserves several GB of virtual addresses
    # when the layout model loads; under a 1.6 GB cap its threads wait forever on a failed allocation.
    memory = int(os.environ.get("PDF_ADDRESS_SPACE", "1600000000"))
    # O-10: never more than half of the container limit, so one PDF cannot take the worker down with it.
    try:
        container = open("/sys/fs/cgroup/memory.max").read().strip()
        if container.isdigit():
            memory = min(memory, int(container) // 2)
    except OSError:
        pass
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 125))
    layout_gpu.enable()
    pymupdf.set_messages(fd=2)  # library warnings go to stderr, so stdout carries only the JSON result
    try:
        print(json.dumps(extract(sys.argv[1]), ensure_ascii=False))
    except RocmOcrError:
        raise SystemExit(ROCM_OCR_FAILED) from None

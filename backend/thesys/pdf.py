"""Entry point for the resource-limited PDF extraction process."""
import json
import os
import re
import resource
import sys

import pymupdf

DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def garbled(text):
    """Detect text layers with broken font encodings, which extract as replacement or private-use characters."""
    visible = [char for char in text if not char.isspace()]
    if len(visible) < 200:
        return False
    broken = sum(char == "\ufffd" or "\ue000" <= char <= "\uf8ff" or ord(char) < 32 for char in visible)
    letters = sum(char.isalpha() for char in visible)
    return broken / len(visible) > .05 or letters / len(visible) < .45


def extract(path):
    memory = 1_600_000_000
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 125))
    with pymupdf.open(path) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or not 0 < len(pdf) <= 1500:
            raise ValueError("PDF protegido, inválido ou acima de 1500 páginas.")
        pages = []
        ocr_pages = []
        for index, page in enumerate(pdf, 1):
            blocks = page.get_text("blocks", sort=True)
            text = "\n\n".join(block[4].strip() for block in blocks if block[6] == 0)
            review = len(re.sub(r"\s", "", text)) < 40 or garbled(text)
            if review and os.environ.get("OCR_ENABLED") == "1":
                try:
                    recognized = page.get_text(textpage=page.get_textpage_ocr(language="por+eng", dpi=220, full=True))
                except RuntimeError:
                    recognized = ""
                # A page recognized with readable text no longer blocks the audit; it stays listed as OCR.
                if len(re.sub(r"\s", "", recognized)) >= 40 and not garbled(recognized):
                    text, review = recognized, False
                    ocr_pages.append(index)
            if len(text) > 160_000 or sum(len(p["text"]) for p in pages) + len(text) > 12_000_000:
                raise ValueError("PDF excede o limite de texto extraído.")
            label = page.get_label()
            pages.append({"number": index, "text": text, "review": review, "printed": label or None})

        raw = pdf.metadata or {}
        first = pages[0]["text"]
        top = first[:2200]
        doi = DOI.search(top)
        year = YEAR.search(top)
        title = (raw.get("title") or "").strip() or next(
            (line.strip() for line in first.splitlines() if len(line.strip()) > 12), ""
        )
        return {
            "metadata": {"title": title[:350], "authors": (raw.get("author") or "")[:350],
                         "doi": doi[0].rstrip(".,;)") if doi else None, "year": int(year[0]) if year else None,
                         "pages": len(pages), "review_pages": [p["number"] for p in pages if p["review"]],
                         "ocr_pages": ocr_pages},
            "pages": pages,
        }


if __name__ == "__main__":
    print(json.dumps(extract(sys.argv[1]), ensure_ascii=False))

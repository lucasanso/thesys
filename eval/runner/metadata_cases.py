"""Evaluate native PDF metadata against JATS on an existing document-level split."""
import argparse
import collections
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

import pymupdf
from thesys.pdf import COVER_PAGE, pdf_metadata


def words(value):
    plain = unicodedata.normalize("NFKD", value or "").casefold()
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in plain if not unicodedata.combining(c))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--split", choices=["tuning", "validation"], required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    ids = json.loads((args.corpus/"split.json").read_text())[args.split]
    counts = collections.Counter()
    for pmc in ids:
        try:
            meta = ET.parse(args.corpus/"data/xml"/(pmc+".xml")).find(".//front/article-meta")
            title = "".join(meta.find("title-group/article-title").itertext())
            first_author = meta.find(".//contrib[@contrib-type='author']/name/surname")
            if first_author is None:
                first_author = meta.find(".//contrib[@contrib-type='author']/string-name/surname")
            years = {n.text for n in meta.findall("pub-date/year")}
            with pymupdf.open(args.corpus/"data/pdf"/(pmc+".pdf")) as pdf:
                pages = ["\n\n".join(b[4].strip() for b in page.get_text("blocks",sort=True) if b[6]==0)
                         for page in list(pdf.pages(0,min(2,len(pdf))))]
                number = next((i for i,p in enumerate(pages) if not COVER_PAGE.search(p[:3000])),0)
                result = pdf_metadata(pdf, pages[number], number)
        except (OSError, ValueError, ET.ParseError, AttributeError, IndexError, RuntimeError):
            counts["missing_or_unreadable"] += 1
            continue
        counts["evaluated"] += 1
        counts["title_correct"] += words(result["title"]) == words(title)
        counts["year_correct"] += str(result["year"]) in years
        if first_author is not None and first_author.text:
            counts["with_first_author"] += 1
            lead = words(result["authors"].partition(";")[0])
            counts["first_surname_present"] += (" "+words(first_author.text)+" ") in (" "+lead+" ")
    args.out.write_text(json.dumps({"split":args.split,"requested":len(ids),**counts},indent=2))
    print(args.out.read_text())


if __name__ == "__main__":
    main()

"""T-05 / R-10: compares the metadata Thesys extracted for each corpus PDF with the JATS of the same article.

    python metadata_eval.py --project-name "..." --jats ../corpus/data/xml     (inside the worker image)
Prints the accuracy of first author, year and title (target >= 95% each) and the field origins
(pdf, crossref, openalex, manual), so the gain of OPEN_METADATA=1 is measured, not assumed.
"""
import argparse, json, os, re, sys, unicodedata
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "corpus"))


def norm(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def main():
    import ncbi
    from thesys.db import db
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--jats", required=True)
    args = parser.parse_args()
    with db() as conn:
        project = conn.execute("SELECT id FROM projects WHERE name=?", (args.project_name,)).fetchone()[0]
        rows = conn.execute("SELECT name, metadata FROM documents WHERE project=? AND status='ready'", (project,)).fetchall()
    hits = {"first_author": 0, "year": 0, "title": 0}
    origins, total = {}, 0
    for name, raw in rows:
        path = os.path.join(args.jats, name.rsplit(".", 1)[0] + ".xml")
        if not os.path.exists(path):
            continue
        truth = ncbi.metadata(ET.parse(path).getroot())
        meta = json.loads(raw or "{}")
        total += 1
        authors = norm(meta.get("authors"))
        hits["first_author"] += bool(truth["authors"]) and norm(truth["authors"][0]) in authors.split()[:6]
        hits["year"] += str(meta.get("year") or "") == truth["year"]
        hits["title"] += norm(meta.get("title")) == norm(truth["title"])
        for field, origin in (meta.get("field_origin") or {}).items():
            origins[f"{field}:{origin}"] = origins.get(f"{field}:{origin}", 0) + 1
    for field, value in hits.items():
        print(f"{field:13s} {value}/{total} = {value / max(1, total):.1%}")
    print("origens:", dict(sorted(origins.items())))


if __name__ == "__main__":
    main()

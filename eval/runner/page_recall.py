"""Measure retrieval conditional on the cited article in cases with a literal source sentence.

Gold pages are located in the stored PDF independently of the ranking. Report the
number excluded because the sentence cannot be found. No answer labels go into a query.
"""
import argparse
import json
import re
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from thesys import case_metrics, judgment, retrieval
from thesys.db import db


def normalized(text):
    text = unicodedata.normalize("NFKC", retrieval.readable(text)).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    counts = Counter()
    with db() as conn:
        docs = {r[0]: {"id":r[0], "metadata":json.loads(r[1])} for r in conn.execute(
            "select id,metadata from documents where project=? and status='ready' and kind='article'",(args.project,))}
        pages = {}
        for doc, number, text in conn.execute("select p.document,p.number,p.text from pages p join documents d "
                "on p.document=d.id where d.project=? and d.kind='article' and d.status='ready'", (args.project,)):
            pages.setdefault(doc, []).append((number, normalized(text)))
    inputs = []
    for case in cases:
        if case_metrics.label(case) != "sustentada" or not case.get("source_sentence"):
            continue
        counts["eligible"] += 1
        gold = normalized(case["source_sentence"])
        matches = {page for page, text in pages.get(case["doc"], ()) if gold and gold in text}
        if matches:
            inputs.append((case["doc"], case["claim"],matches))
    def rank(item):
        doc, query, gold = item
        run = {"id":"benchmark-page-recall", "project":args.project,"scope":{"language":"pt"},"corpus":[docs[doc]]}
        searches = judgment.queries(run, {"claim":query,"quote":query}, query, [doc])
        ranked = judgment.cited_passages(run, searches, [doc], 40, 20, search=retrieval.retrieve, passage_size=1400)
        return next((i for i,row in enumerate(ranked,1) if row["page"] in gold), 21)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for position in pool.map(rank, inputs):
            counts["located"] += 1
            counts["found_at_8"] += position <= 8
            counts["found_at_20"] += position <= 20
    args.out.write_text(json.dumps(counts, indent=2))
    print(dict(counts))


if __name__ == "__main__":
    main()

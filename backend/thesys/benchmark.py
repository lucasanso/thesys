"""Evaluate retrieval and recorded classifications against a local annotated JSON set."""
import argparse
import json
import random
from collections import Counter
from pathlib import Path

from .audit import CLASSES
from .db import db
from .retrieval import retrieve


def classification(pairs):
    confusion = Counter(pairs)
    support = Counter(gold for gold, _ in pairs)
    predicted = Counter(verdict for _, verdict in pairs)
    classes = [label for label in CLASSES if support[label]]
    scores = [2 * confusion[label, label] / (support[label] + predicted[label]) for label in classes]
    alert = "contraditória"
    return (sum(scores) / len(scores) if scores else None,
            confusion[alert, alert] / predicted[alert] if predicted[alert] else None)


def interval(samples):
    defined = sorted(value for value in samples if value is not None)
    if not defined:
        return None
    return [defined[int(0.025 * (len(defined) - 1))], defined[int(0.975 * (len(defined) - 1))]]


def score(items):
    hits = [item["recall"] for item in items if item["recall"] is not None]
    pairs = [(item["verdict"], item["prediction"]) for item in items]
    macro, contradiction = classification(pairs)
    return (sum(hits) / len(hits) if hits else None, macro, contradiction)


def aggregate(items):
    names = ("recall_at_20", "macro_f1", "contradiction_precision")
    rng = random.Random(4680)
    by_group = {}
    for item in items:
        by_group.setdefault(item["group"], []).append(item)
    groups = list(by_group)
    draws = [score([item for group in rng.choices(groups, k=len(groups)) for item in by_group[group]])
             for _ in range(1000)] if groups else []
    return {"sample": len(items), "retrieval_sample": sum(item["recall"] is not None for item in items),
            "groups": len(groups), "missing_predictions": sum(item["prediction"] is None for item in items),
            "metrics": {name: {"value": score(items)[index], "ci_95": interval([draw[index] for draw in draws])}
                        for index, name in enumerate(names)}}


def run_benchmark(project, annotation):
    with db() as conn:
        run = conn.execute("SELECT corpus,status FROM audits WHERE id=? AND project=?",
                           (annotation["audit"], project)).fetchone()
        if not run or run["status"] != "completed":
            raise ValueError("Selecione uma auditoria concluída deste projeto.")
        document_ids = {item["id"] for item in json.loads(run["corpus"])}
        existing_pages = {(row[0], row[1]) for row in conn.execute("""
            SELECT p.document,p.number FROM pages p JOIN documents d ON d.id=p.document WHERE d.project=?
        """, (project,))}
        predictions = {row[0]: json.loads(row[1])["verdict"] for row in conn.execute("""
            SELECT r.claim_id,r.payload FROM results r JOIN audits a ON a.id=r.audit
            WHERE a.id=? AND a.project=?
        """, (annotation["audit"], project))}
    cases = []
    for item in annotation["cases"]:
        if item["verdict"] not in CLASSES:
            raise ValueError(f"Classificação inválida: {item['verdict']}")
        docs = item["cited_documents"]
        expected = {(page["document"], page["page"]) for page in item["evidence"]}
        if set(docs) - document_ids or any(doc not in docs for doc, _ in expected):
            raise ValueError("A anotação referencia documento fora do corpus citado ou do projeto.")
        if expected - existing_pages:
            raise ValueError("A anotação contém uma página inexistente.")
        candidates = retrieve(project, item["claim"], docs, candidate_limit=20, limit=20) if expected else []
        locations = {(row["document"], row["page"]) for row in candidates}
        cases.append({**item, "recall": len(locations & expected) / len(expected) if expected else None,
                      "prediction": predictions.get(item.get("claim_id"))})
    subsets = {}
    for item in cases:
        for field in ("language", "type"):
            subsets.setdefault(f"{field}:{item[field]}", []).append(item)
    return {"overall": aggregate(cases), "subsets": {label: aggregate(items) for label, items in subsets.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("annotations", type=Path)
    args = parser.parse_args()
    result = run_benchmark(args.project, json.loads(args.annotations.read_text()))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

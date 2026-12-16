"""Evaluate retrieval and recorded classifications against a local annotated JSON set."""
import argparse
import json
import os
import random
from collections import Counter
from pathlib import Path

from .audit import CLASSES
from .calibration import expected_error, fit_calibration
from .citations import CITATION_ORIGINS
from .db import db
from .evidence import normalize, quote_span
from .retrieval import retrieve


def classification(pairs):
    confusion = Counter(pairs)
    support = Counter(gold for gold, _ in pairs)
    predicted = Counter(verdict for _, verdict in pairs)
    classes = [label for label in CLASSES if support[label]]
    scores = [2 * confusion[label, label] / (support[label] + predicted[label]) for label in classes]
    alert, supported = "contraditória", "sustentada"
    return (sum(scores) / len(scores) if scores else None,
            confusion[alert, alert] / predicted[alert] if predicted[alert] else None,
            confusion[supported, supported] / predicted[supported] if predicted[supported] else None)


def interval(samples):
    defined = sorted(value for value in samples if value is not None)
    if not defined:
        return None
    return [defined[int(0.025 * (len(defined) - 1))], defined[int(0.975 * (len(defined) - 1))]]


def score(items):
    hits = [item["recall"] for item in items if item["recall"] is not None]
    top_eight = [item["recall_at_8"] for item in items if item.get("recall_at_8") is not None]
    top_three = [item["hit_at_3"] for item in items if item.get("hit_at_3") is not None]
    pairs = [(item["verdict"], item["prediction"]) for item in items]
    macro, contradiction, supported = classification(pairs)
    undecided = sum(item["prediction"] == "indeterminada" for item in items) / len(items) if items else None
    return (sum(hits) / len(hits) if hits else None, sum(top_eight) / len(top_eight) if top_eight else None, macro,
            contradiction, supported, undecided, sum(top_three) / len(top_three) if top_three else None)


def aggregate(items):
    names = ("recall_at_20", "recall_at_8", "macro_f1", "contradiction_precision", "supported_precision",
             "indeterminate_rate", "hit_at_3")
    rng = random.Random(4680)
    by_group = {}
    for item in items:
        by_group.setdefault(item["group"], []).append(item)
    groups = list(by_group)
    draws = [score([item for group in rng.choices(groups, k=len(groups)) for item in by_group[group]])
             for _ in range(1000)] if groups else []
    bands = {}
    for low, high in ((0, 54), (55, 74), (75, 100)):
        sample = [item for item in items if (value := item.get("confidence")) is not None and low <= value <= high]
        bands[f"{low}-{high}"] = {"sample": len(sample), "accuracy":
                                sum(item["prediction"] == item["verdict"] for item in sample) / len(sample) if sample else None}
    stages = {}
    for name in ("claim_extracted", "citation_detected", "source_resolved"):
        sample = [item[name] for item in items if item.get(name) is not None]
        stages[name] = {"sample": len(sample), "rate": sum(sample) / len(sample) if sample else None}
    measured = score(items)
    return {"sample": len(items), "retrieval_sample": sum(item["recall"] is not None for item in items), "stages": stages,
            "groups": len(groups), "missing_predictions": sum(item["prediction"] is None for item in items),
            "confidence_bands": bands, "fallback_rate": sum(bool(item.get("fallback")) for item in items) / len(items) if items else None,
            "indeterminate_reasons": dict(Counter(item.get("reason_code") or "outro" for item in items
                                                  if item["prediction"] == "indeterminada")),
            "ece": expected_error([(item["confidence"] / 100, item["prediction"] == item["verdict"])
                                   for item in items if item.get("confidence") is not None]),
            "metrics": {name: {"value": measured[index], "ci_95": interval([draw[index] for draw in draws])}
                        for index, name in enumerate(names)}}


def run_benchmark(project, annotation, *, calibrate=False, search="annotated"):
    with db() as conn:
        run = conn.execute("SELECT corpus,status FROM audits WHERE id=? AND project=?",
                           (annotation["audit"], project)).fetchone()
        if not run or run["status"] != "completed":
            raise ValueError("Selecione uma auditoria concluída deste projeto.")
        document_ids = {item["id"] for item in json.loads(run["corpus"])}
        existing_pages = {(row[0], row[1]) for row in conn.execute("""
            SELECT p.document,p.number FROM pages p JOIN documents d ON d.id=p.document WHERE d.project=?
        """, (project,))}
        predictions = {row[0]: json.loads(row[1]) for row in conn.execute("""
            SELECT r.claim_id,r.payload FROM results r JOIN audits a ON a.id=r.audit
            WHERE a.id=? AND a.project=?
        """, (annotation["audit"], project))}
    cases = []
    by_page = {}
    for prediction in predictions.values():
        location = prediction.get("location", {})
        if prediction.get("extraction_status") not in {"sem_afirmacao", "sem_citacao", "localizacao_nao_confirmada", "trecho_original"}:
            by_page.setdefault(location.get("page"), []).append(prediction)
    for item in annotation["cases"]:
        if item["verdict"] not in CLASSES:
            raise ValueError(f"Classificação inválida: {item['verdict']}")
        explicit = item.get("cited_documents", [])
        if search == "cited" and not explicit:
            continue
        unrestricted = search == "unrestricted" or search == "annotated" and item.get("unrestricted", not explicit)
        docs = sorted(document_ids) if unrestricted else explicit
        expected = {(page["document"], page["page"]) for page in item["evidence"]}
        if set(explicit) - document_ids or any(doc not in docs for doc, _ in expected):
            raise ValueError("A anotação referencia documento fora do corpus citado ou do projeto.")
        if expected - existing_pages:
            raise ValueError("A anotação contém uma página inexistente.")
        candidates = retrieve(project, item["claim"], docs, candidate_limit=60 if unrestricted else 20, limit=20,
                              unrestricted=unrestricted) if expected else []
        locations = {(row["document"], row["page"]) for row in candidates}
        first_pages = {(row["document"], row["page"]) for row in candidates[:8]}
        top_documents = list(dict.fromkeys(row["document"] for row in candidates))[:3]
        hit_at_3 = bool(set(top_documents) & {doc for doc, _ in expected}) if expected and unrestricted else None
        prediction = predictions.get(item.get("claim_id"), {})
        anchor = item.get("target")
        if not prediction and anchor:
            matches = [row for row in by_page.get(anchor["page"], []) if quote_span(row["quote"], anchor["quote"])]
            prediction = next((row for row in matches if normalize(row["claim"]) == normalize(item["claim"])),
                              matches[0] if len(matches) == 1 else {})
        predicted_origin = prediction.get("citation_origin")
        origin = item.get("citation_origin")
        if origin is not None and origin not in CITATION_ORIGINS:
            raise ValueError(f"Origem de citação inválida: {origin}")
        confidence = prediction.get("confidence", {})
        cases.append({**item, "search": "unrestricted" if unrestricted else "cited", "hit_at_3": hit_at_3, "recall": len(locations & expected) / len(expected) if expected else None,
                      "recall_at_8": len(first_pages & expected) / len(expected) if expected else None,
                      "prediction": prediction.get("verdict"), "confidence": confidence.get("score"),
                      "claim_extracted": bool(prediction and quote_span(prediction.get("quote", ""), anchor["quote"])) if anchor else None,
                      "citation_detected": predicted_origin == origin if origin is not None else None,
                      "source_resolved": set(prediction.get("citation_documents", ())) == set(explicit)
                      if "cited_documents" in item and origin in {"explicita", "herdada"} else None,
                      "reason_code": prediction.get("reason_code"),
                      "raw_confidence": confidence.get("base_score", confidence.get("score")),
                      "fallback": prediction.get("extraction_issue") is not None
                      or prediction.get("extraction_status") in {"localizacao_nao_confirmada", "trecho_original"}})
    if calibrate:
        records = [{"group": row["group"], "score": row["raw_confidence"], "correct": row["prediction"] == row["verdict"]}
                   for row in cases if row["raw_confidence"] is not None]
        return {**fit_calibration(records), "model": os.environ.get("LLM_MODEL", ""),
                "revision": os.environ.get("LLM_MODEL_REVISION", "")}
    subsets = {}
    for item in cases:
        for field in ("search", "language", "type", "citation_origin"):
            if field in item:
                subsets.setdefault(f"{field}:{item[field]}", []).append(item)
    return {"overall": aggregate(cases), "subsets": {label: aggregate(items) for label, items in subsets.items()}}


def reviewed_annotations(project, audit):
    with db() as conn:
        run = conn.execute("SELECT document,scope,corpus FROM audits WHERE id=? AND project=? AND status='completed'",
                           (audit, project)).fetchone()
        if not run:
            raise ValueError("Selecione uma auditoria concluída deste projeto.")
        corpus = {row["id"] for row in json.loads(run["corpus"])}
        scope = json.loads(run["scope"])
        reviewed = conn.execute("SELECT claim_id,payload,review FROM results WHERE audit=? AND review IS NOT NULL", (audit,))
        cases = []
        for row in reviewed:
            prediction, review = json.loads(row["payload"]), json.loads(row["review"])
            evidence = [review["evidence"]] if review.get("evidence") and review["evidence"]["document"] in corpus else []
            cases.append({"claim_id": row["claim_id"], "claim": prediction["claim"], "group": run["document"],
                          "language": scope.get("language", "und"), "type": scope.get("material_kind", "thesis"),
                          "verdict": review["verdict"], "false_positive": bool(review.get("false_positive")),
                          "evidence": [{k: item[k] for k in ("document", "page")} for item in evidence],
                          "cited_documents": [item["document"] for item in evidence]})
        return {"audit": audit, "cases": cases}


def calibrate_from_reviews(project, audits):
    """Fit the confidence calibration from the researcher's reviews ("Concordo/Discordo") of several audits."""
    records = []
    for audit in audits:
        annotation = reviewed_annotations(project, audit)
        if not annotation["cases"]:
            continue
        with db() as conn:
            predictions = {row[0]: json.loads(row[1]) for row in conn.execute(
                "SELECT claim_id,payload FROM results WHERE audit=?", (audit,))}
        for case in annotation["cases"]:
            prediction = predictions.get(case["claim_id"], {})
            confidence = prediction.get("confidence", {})
            score = confidence.get("base_score", confidence.get("score"))
            if score is not None:
                records.append({"group": f"{audit}:{prediction.get('location', {}).get('page', 0)}", "score": score,
                                "correct": prediction.get("verdict") == case["verdict"]})
    if not records:
        raise ValueError("Nenhuma revisão com índice de confiança foi encontrada nas auditorias indicadas.")
    return {**fit_calibration(records), "model": os.environ.get("LLM_MODEL", ""),
            "revision": os.environ.get("LLM_MODEL_REVISION", ""), "audits": list(audits)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("annotations", type=Path, nargs="?")
    parser.add_argument("--search", choices=("annotated", "cited", "unrestricted"), default="annotated")
    parser.add_argument("--max-fallback", type=float)
    parser.add_argument("--max-ece", type=float)
    parser.add_argument("--min-recall-at-8", type=float)
    parser.add_argument("--from-reviews", metavar="AUDIT")
    parser.add_argument("--calibrate", action="store_true")
    parser.add_argument("--calibrate-from-reviews", metavar="AUDIT", nargs="+")
    parser.add_argument("--min-macro-f1", type=float)
    parser.add_argument("--min-supported-precision", type=float)
    parser.add_argument("--max-indeterminate-rate", type=float)
    args = parser.parse_args()
    if args.calibrate_from_reviews:
        result = calibrate_from_reviews(args.project, args.calibrate_from_reviews)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(0 if result["ece"] <= .10 else 1)
    if args.from_reviews:
        print(json.dumps(reviewed_annotations(args.project, args.from_reviews), ensure_ascii=False, indent=2))
        return
    if args.annotations is None:
        parser.error("indique um arquivo de anotações ou --from-reviews")
    result = run_benchmark(args.project, json.loads(args.annotations.read_text()), calibrate=args.calibrate, search=args.search)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.calibrate:
        raise SystemExit(0 if result["ece"] <= .10 else 1)
    fallback = result["overall"]["fallback_rate"]
    if args.max_fallback is not None and (fallback is None or fallback > args.max_fallback):
        raise SystemExit(1)
    calibration = result["overall"]["ece"]
    if args.max_ece is not None and (calibration is None or calibration > args.max_ece):
        raise SystemExit(1)
    measured = result["overall"]["metrics"]
    for limit, name, below in ((args.min_macro_f1, "macro_f1", True),
                               (args.min_supported_precision, "supported_precision", True),
                               (args.max_indeterminate_rate, "indeterminate_rate", False)):
        value = measured[name]["value"]
        if limit is not None and (value is None or (value < limit if below else value > limit)):
            raise SystemExit(1)
    recall = result["overall"]["metrics"]["recall_at_8"]["value"]
    if args.min_recall_at_8 is not None and (recall is None or recall < args.min_recall_at_8):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

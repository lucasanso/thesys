"""Measure archived chat responses against independently annotated questions."""
import argparse
import json
import math
from collections import Counter
from pathlib import Path

from .chat_grounding import MARKER, factual_text, sentence_parts
from .db import db
from .evidence import quote_span

COUNTS = {"direct": 20, "follow_up": 5, "writing": 5, "uncovered": 5, "material": 10, "form": 5}


def percentile(values):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(.95 * len(ordered)) - 1)] if ordered else None


def measure(cases):
    counts = Counter(row["category"] for row in cases)
    factual = supported = cited = listed = risky_material = material_sentences = 0
    outside = correct_refusals = expected_errors = detected_errors = 0
    latency = {False: [], True: []}
    for case in cases:
        answer = case["response"]
        sentences = list(sentence_parts(answer["text"]))
        references = set(MARKER.findall(answer["text"]))
        sources = {row["id"]: row for row in answer.get("evidence", []) if row.get("id")}
        material = {row["id"]: row for row in answer.get("material", []) if row.get("id")}
        all_listed = sources.keys() | material.keys()
        listed += len(all_listed)
        cited += len(references & all_listed)
        for sentence in sentences:
            ids = set(MARKER.findall(sentence))
            if (ids & material.keys() and not ids & sources.keys()
                    and not (answer.get("coverage") == "forma" and sentence.startswith("Material revisado "))):
                material_sentences += 1
                risky_material += not sentence.startswith("O material afirma que")
            if not ids & sources.keys():
                if (not ids and answer.get("coverage") in {"completa", "parcial"} and not sentence.startswith((
                    "A Biblioteca permite", "Não encontrei base para", "Para conferir", "Localizei estas publicações",
                    "Trechos da Biblioteca", "A síntese requer"
                ))):
                    factual += 1
                continue
            factual += 1
            claim = factual_text(sentence)
            if any(quote_span(claim, annotation["claim"]) and
                   any(sources[alias]["document"] == annotation["document"]
                       and sources[alias]["page"] == annotation["page"]
                       and quote_span(sources[alias]["quote"], annotation["quote"])
                       for alias in ids & sources.keys())
                   for annotation in case.get("supported", [])):
                supported += 1
        if case["category"] == "uncovered":
            outside += 1
            correct_refusals += answer.get("coverage") == "ausente" and not sources
        errors = case.get("errors", [])
        expected_errors += len(errors)
        detected_errors += sum(any(quote_span(factual_text(sentence), error)
                                   and bool(set(MARKER.findall(sentence)) & sources.keys())
                                   for sentence in sentences) for error in errors)
        if case.get("seconds") is not None:
            latency[case["category"] in {"material", "form"}].append(case["seconds"])
    return {"sample": dict(counts), "factual_support": supported / factual if factual else None,
            "listed_and_cited": cited / listed if listed else None,
            "material_as_fact": risky_material / material_sentences if material_sentences else 0.,
            "outside_refusal": correct_refusals / outside if outside else None,
            "material_errors_detected": detected_errors / expected_errors if expected_errors else None,
            "p95_no_material": percentile(latency[False]), "p95_material": percentile(latency[True])}


def passes(metrics):
    minima = {"factual_support": .95, "listed_and_cited": 1., "outside_refusal": 1., "material_errors_detected": .8}
    maxima = {"material_as_fact": 0., "p95_no_material": 20., "p95_material": 60.}
    return (all(metrics["sample"].get(kind, 0) >= total for kind, total in COUNTS.items())
            and all(metrics[key] is not None and metrics[key] >= minimum for key, minimum in minima.items())
            and all(metrics[key] is not None and metrics[key] <= maximum for key, maximum in maxima.items()))


def from_project(project, annotations):
    with db() as conn:
        rows = {row["id"]: row for row in conn.execute("""SELECT id,question,response FROM chat WHERE project=?""", (project,))}
    cases = []
    for annotation in annotations:
        key = annotation["turn"]
        if key not in rows or rows[key]["question"] != annotation["question"]:
            raise ValueError(f"Pergunta anotada não encontrada no projeto: {key}.")
        cases.append({**annotation, "response": json.loads(rows[key]["response"])})
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("annotations", type=Path)
    parser.add_argument("--gate", action="store_true")
    args = parser.parse_args()
    metrics = measure(from_project(args.project, json.loads(args.annotations.read_text())))
    print(json.dumps(metrics, indent=2, ensure_ascii=False))
    raise SystemExit(1 if args.gate and not passes(metrics) else 0)


if __name__ == "__main__":
    main()

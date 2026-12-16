"""Measure citation resolution, citation linking and sentence segmentation on a fixed annotated set.

These steps run without the language model, so the benchmark is cheap enough to run on every change:

    PYTHONPATH=backend python -m thesys.citation_benchmark backend/tests/fixtures/citation_benchmark.json
"""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from .citations import link_citation, resolve_sources
from .segmentation import excerpt_spans


def outcome(citation, bibliography, corpus):
    ids, pending = resolve_sources(citation, bibliography, corpus)
    if ids and not pending:
        return ids if len(ids) > 1 else ids[0]
    if ids:
        return ids
    states = {state for _, state, _ in pending}
    return "ambígua" if "ambígua" in states else "não localizada"


def evaluate(data):
    by_kind = defaultdict(Counter)
    failures = []
    for case in data["resolution"]:
        found = outcome(case["citation"], data["bibliography"], data["corpus"])
        expected = sorted(case["expected"]) if isinstance(case["expected"], list) else case["expected"]
        hit = (sorted(found) if isinstance(found, list) else found) == expected
        by_kind[case["kind"]]["hit" if hit else "miss"] += 1
        if not hit:
            failures.append({"step": "resolução", "case": case["citation"], "expected": expected, "found": found})
    links = Counter()
    for case in data["linking"]:
        found, how = link_citation(case["text"], case["start"], case["end"])
        hit = found == case["expected"]
        # A wrong source is worse than none: it produces false "fora do escopo" or "não sustentada" verdicts.
        links["hit" if hit else "wrong" if found and case["expected"] != found else "missed"] += 1
        if not hit:
            failures.append({"step": "vínculo", "case": case["text"], "expected": case["expected"], "found": found,
                             "link": how})
    segments = Counter()
    for case in data["segmentation"]:
        count = len(excerpt_spans(case["text"]))
        segments["hit" if count == case["sentences"] else "miss"] += 1
        if count != case["sentences"]:
            failures.append({"step": "segmentação", "case": case["text"], "expected": case["sentences"], "found": count})

    def rate(counter, key="hit"):
        total = sum(counter.values())
        return counter[key] / total if total else None

    resolution = sum((by_kind.values()), Counter())
    return {"resolution_accuracy": rate(resolution), "resolution_cases": sum(resolution.values()),
            "resolution_by_kind": {kind: rate(counter) for kind, counter in sorted(by_kind.items())},
            "linking_accuracy": rate(links), "wrong_link_rate": rate(links, "wrong"), "linking_cases": sum(links.values()),
            "segmentation_accuracy": rate(segments), "segmentation_cases": sum(segments.values()),
            "failures": failures}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--min-resolution", type=float, default=0)
    parser.add_argument("--max-wrong-link", type=float, default=1)
    args = parser.parse_args()
    result = evaluate(json.loads(args.dataset.read_text()))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["resolution_accuracy"] < args.min_resolution or result["wrong_link_rate"] > args.max_wrong_link:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

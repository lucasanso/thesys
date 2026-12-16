"""Compare the baseline and candidate quality reports before promoting an optimization."""
import argparse
import json
import math
from pathlib import Path

REQUIRED = {"recall_at_8": .01, "recall_at_20": .01, "macro_f1": .01, "contradiction_precision": 0.}


def evaluate(baseline, candidate):
    errors = []

    def compare(label, baseline_value, candidate_value, tolerance):
        if not all(type(value) in {int, float} and math.isfinite(value) and 0 <= value <= 1
                   for value in (baseline_value, candidate_value)):
            errors.append(f"{label}: métrica ausente ou inválida.")
        elif baseline_value - candidate_value > tolerance + 1e-12:
            errors.append(f"{label}: {baseline_value:.4f} → {candidate_value:.4f}.")

    for mode in ("cited", "unrestricted"):
        before = baseline.get(mode, {}).get("overall", {})
        after = candidate.get(mode, {}).get("overall", {})
        if not before.get("sample") or before.get("sample") != after.get("sample"):
            errors.append(f"{mode}: use as mesmas anotações.")
        metrics = {**REQUIRED, "hit_at_3": .01} if mode == "unrestricted" else REQUIRED
        for metric, tolerance in metrics.items():
            compare(f"{mode}/{metric}", before.get("metrics", {}).get(metric, {}).get("value"),
                    after.get("metrics", {}).get(metric, {}).get("value"), tolerance)
    before, after = baseline.get("citation", {}), candidate.get("citation", {})
    if not before.get("resolution_cases") or before.get("resolution_cases") != after.get("resolution_cases"):
        errors.append("Resolução de citações: use o mesmo conjunto de referências.")
    compare("Resolução de citações", before.get("resolution_accuracy"), after.get("resolution_accuracy"), 0.)
    return {"passed": not errors, "failures": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="JSON com relatórios cited, unrestricted e citation")
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    result = evaluate(json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text()))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()

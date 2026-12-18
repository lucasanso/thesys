"""O-02 / T-04: calibrated confidence from the signals of every step, trained on the tuning cases only.

The verdict still comes from the readings and the rules; this model replaces the heuristic confidence score with
the probability that the verdict is right, learned from labelled cases (R-41: ECE <= 0.05).

    python -m thesys.decisor train ajuste-1.json [ajuste-2.json ...] --out /srv/models/decisor.json
    (then set DECISOR_MODEL=/srv/models/decisor.json; without it the heuristic score is kept)

Signals: verdict, NLI entailment and contradiction, numeric conflicts and numbers to review, scope match,
whether the readings agreed, the citation status, number of quoted sources, heuristic score and, for an uncited
claim, the attribution score, its margin and the number of candidate articles.
"""
import argparse
import json
import math
import os
from functools import lru_cache
from pathlib import Path

VERDICTS = ("sustentada", "parcial", "contraditória", "não sustentada", "fora do escopo da fonte",
            "fonte não disponível", "sem referência", "sem atribuição")
SCOPES = ("direto", "parcial", "incerto", "incompatível")
STATUSES = ("localizada", "desambiguada", "ambígua", "não localizada", "sem citação")
# Version 2 calibrates every conclusive verdict, the uncited ones included (docs 4.2.2: before it, a confidence of
# 0.99 was right in 45% of the Tese cases). A model trained on other features is ignored.
VERSION = 2


def features(result):
    inference = result.get("inference") or {}
    confidence = result.get("confidence") or {}
    # A recorded result keeps the heuristic score beside the calibrated one; the decisor learns from the heuristic.
    heuristic = confidence["heuristic_score"] if "heuristic_score" in confidence else confidence.get("score")
    attribution = result.get("attribution_score") or {}
    best, margin = attribution.get("score"), attribution.get("margin")
    vector = [1.]
    vector += [float(result.get("verdict") == name) for name in VERDICTS]
    vector += [float(result.get("scope_match") == name) for name in SCOPES]
    vector += [float(result.get("citation_status") == name) for name in STATUSES]
    vector += [float(inference.get("entailment", 0.)), float(inference.get("contradiction", 0.)),
               float(bool(inference)), float(bool(result.get("numeric_conflicts"))),
               float(bool(result.get("numbers_to_review"))), float(bool(result.get("readings"))),
               min(3., len({e.get("document") for e in result.get("evidence") or []})) / 3,
               (heuristic / 100) if isinstance(heuristic, (int, float)) else .5,
               float(isinstance(heuristic, (int, float))),
               float(result.get("settled_by") == "verificacao_independente"),
               float(isinstance(best, (int, float))),
               max(-3., min(3., best)) / 3 if isinstance(best, (int, float)) else 0.,
               max(0., min(3., margin)) / 3 if isinstance(margin, (int, float)) else 0.,
               min(3., len(attribution.get("candidates") or ())) / 3]
    return vector


def sigmoid(value):
    return 1 / (1 + math.exp(-max(-30., min(30., value))))


def train(rows, labels, epochs=3000, rate=.3, l2=1e-3):
    """Plain logistic regression by gradient descent (no extra dependency)."""
    weights = [0.] * len(rows[0])
    for _ in range(epochs):
        gradient = [0.] * len(weights)
        for row, label in zip(rows, labels):
            error = sigmoid(sum(w * x for w, x in zip(weights, row))) - label
            for index, value in enumerate(row):
                gradient[index] += error * value
        weights = [w - rate * (g / len(rows) + l2 * w) for w, g in zip(weights, gradient)]
    return weights


@lru_cache
def model():
    path = os.environ.get("DECISOR_MODEL", "")
    if not path or not Path(path).exists():
        return None
    saved = json.loads(Path(path).read_text())
    weights = saved["weights"]
    return weights if saved.get("version") == VERSION and len(weights) == len(features({})) else None


def calibrated(result):
    """Probability in [0, 100] that the verdict is right, or None without a trained model."""
    weights = model()
    if not weights or result.get("verdict") not in VERDICTS:
        return None
    return round(100 * sigmoid(sum(w * x for w, x in zip(weights, features(result)))))


def main():
    from .case_metrics import correct
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["train"])
    parser.add_argument("runs", type=Path, nargs="+", help="saídas do executor com o campo result (conjunto de ajuste)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows, labels = [], []
    for path in args.runs:
        for case in json.loads(path.read_text(encoding="utf-8")):
            if case.get("verdict") in VERDICTS and case.get("result"):
                rows.append(features(case["result"]))
                labels.append(float(correct(case)))
    if len(rows) < 50:
        raise SystemExit("Poucos casos conclusivos para treinar (mínimo 50).")
    weights = train(rows, labels)
    args.out.write_text(json.dumps({"version": VERSION, "weights": weights, "cases": len(rows), "positive": sum(labels)}))
    print(f"decisor treinado com {len(rows)} casos ({sum(labels):.0f} corretos) em {args.out}")


if __name__ == "__main__":
    main()

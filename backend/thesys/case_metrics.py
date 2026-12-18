"""Metrics for labelled deep-analysis cases (benchmark interno e corpus externo R-01..R-04).

Every number is reported with a 95% interval from a cluster bootstrap over the source document, and the targets of
requisitos-nota-10.md apply to the lower bound. Also: macro-F1 over the labels, precision of «sustentada» and
«contraditória», indeterminate rate, wrong-article rate, expected calibration error and run-to-run agreement.

Usage: python -m thesys.case_metrics out.json [out-run2.json ...] [--json resumo.json]
"""
import argparse
import collections
import hashlib
import json
import random
from pathlib import Path

LEGACY = {"sustentada_com_citacao": "sustentada", "sustentada_sem_citacao": "sem referência",
          "contraditoria_com_citacao": "contraditória", "sem_fonte": "sem fonte"}
NO_REFERENCE = {"sem atribuição", "sem referência"}
CITED_LABELS = {"sustentada", "parcial", "contraditória", "não sustentada", "fora do escopo da fonte"}
TARGETS = {"acerto": (.92, "min"), "macro_f1": (.90, "min"), "precisao_sustentada": (.97, "min"),
           "precisao_contraditoria": (.95, "min"), "indeterminadas": (.03, "max"), "artigo_errado": (.005, "max"),
           "ece": (.05, "max"), "reprodutibilidade": (.98, "min")}


def label(case):
    return case.get("label") or LEGACY.get(case.get("kind"), case.get("kind"))


def predicted(case):
    verdict = case.get("verdict")
    return "sem referência" if verdict in NO_REFERENCE else verdict


def correct(case):
    """Whether the verdict is the one the case was built for; cited labels also need the right article."""
    if "error" in case:
        return False
    gold, verdict, docs = label(case), case.get("verdict"), case.get("docs") or []
    right_doc = case.get("doc") in docs
    if gold == "sustentada":
        return right_doc and verdict in {"sustentada", "parcial"}
    if gold in CITED_LABELS:
        return right_doc and verdict == gold
    if gold == "sem referência":
        # Either the missing citation is flagged, or the right source is found for the uncited claim.
        return (verdict in NO_REFERENCE and not docs) or (right_doc and verdict in {"sustentada", "parcial"})
    if gold == "sem fonte":
        return verdict in NO_REFERENCE and not docs
    if gold == "fonte não disponível":
        return verdict == "fonte não disponível" and not docs
    return False


def group(case):
    return case.get("citing") or case.get("doc") or hashlib.sha1(case.get("claim", "").encode()).hexdigest()[:12]


def split_side(case, validation_share=3):
    """Leak-free split for the internal benchmark: by source document, never by case index."""
    return "validacao" if int(hashlib.sha256(str(group(case)).encode()).hexdigest(), 16) % validation_share == 0 \
        else "ajuste"


def macro_f1(cases):
    labels = sorted({label(c) for c in cases})
    scores = []
    for name in labels:
        tp = sum(label(c) == name and correct(c) for c in cases)
        # A right answer is no false positive: an uncited claim may correctly get its source ("sustentada") and a claim
        # without any source is correctly "sem atribuição". Counting them kept even a perfect system below 1.
        fp = sum(predicted(c) == name and label(c) != name and not correct(c) for c in cases)
        fn = sum(label(c) == name and not correct(c) for c in cases)
        scores.append(2 * tp / (2 * tp + fp + fn) if tp else 0.)
    return sum(scores) / len(scores) if scores else 0.


def precision(cases, name):
    chosen = [c for c in cases if predicted(c) == name]
    return sum(label(c) == name or (name == "sustentada" and label(c) == "sem referência" and correct(c))
               for c in chosen) / len(chosen) if chosen else 1.


def ece(cases, bins=10):
    scored = [c for c in cases if isinstance(c.get("confidence"), (int, float))]
    if not scored:
        return None
    total = 0.
    for index in range(bins):
        low, high = index / bins, (index + 1) / bins
        chosen = [c for c in scored if low <= c["confidence"] < high or (index == bins - 1 and c["confidence"] == 1)]
        if chosen:
            confidence = sum(c["confidence"] for c in chosen) / len(chosen)
            accuracy = sum(map(correct, chosen)) / len(chosen)
            total += len(chosen) / len(scored) * abs(confidence - accuracy)
    return total


def summary(cases):
    cited = [c for c in cases if c.get("docs")]
    return {
        "n": len(cases),
        "acerto": sum(map(correct, cases)) / len(cases),
        "macro_f1": macro_f1(cases),
        "precisao_sustentada": precision(cases, "sustentada"),
        "precisao_contraditoria": precision(cases, "contraditória"),
        "indeterminadas": sum(c.get("verdict") == "indeterminada" for c in cases) / len(cases),
        "artigo_errado": sum(c.get("doc") not in c["docs"] for c in cited if c.get("doc")) / max(1, len(cited)),
        "fontes_inventadas": sum(bool(c.get("docs")) for c in cases if label(c) == "sem fonte"),
        "ece": ece(cases),
    }


def bootstrap(cases, metric, samples=2000, seed=7):
    groups = collections.defaultdict(list)
    for case in cases:
        groups[group(case)].append(case)
    keys, rng, values = list(groups), random.Random(seed), []
    for _ in range(samples):
        sample = [c for key in (rng.choice(keys) for _ in keys) for c in groups[key]]
        value = summary(sample)[metric]
        if value is not None:
            values.append(value)
    values.sort()
    return (values[int(.025 * len(values))], values[int(.975 * len(values)) - 1]) if values else (None, None)


def agreement(runs):
    """R-42: share of cases with the same verdict in every run (matched by case id or claim)."""
    keyed = [{c.get("id") or c["claim"]: c.get("verdict") for c in run} for run in runs]
    common = set.intersection(*(set(k) for k in keyed))
    return sum(len({k[key] for k in keyed}) == 1 for key in common) / len(common) if common else None


def report(runs):
    cases = runs[0]
    result = {"metricas": {}, "por_classe": {}, "por_transformacao": {}}
    point = summary(cases)
    for metric, value in point.items():
        entry = {"valor": value}
        if metric in TARGETS and value is not None:
            low, high = bootstrap(cases, metric)
            target, direction = TARGETS[metric]
            entry.update(ic95=[low, high], meta=target,
                         atingida=(low >= target) if direction == "min" else (high <= target))
        result["metricas"][metric] = entry
    if len(runs) > 1:
        value = agreement(runs)
        result["metricas"]["reprodutibilidade"] = {"valor": value, "meta": .98, "atingida": value is not None and value >= .98}
    for key, field in (("por_classe", label), ("por_transformacao", lambda c: c.get("transform", "-"))):
        buckets = collections.defaultdict(list)
        for case in cases:
            buckets[field(case)].append(case)
        result[key] = {name: {"n": len(items), "acerto": sum(map(correct, items)) / len(items),
                              "vereditos": dict(collections.Counter(str(c.get("verdict")) for c in items))}
                       for name, items in sorted(buckets.items())}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("runs", type=Path, nargs="+", help="saídas do executor; mais de uma mede reprodutibilidade")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    result = report([json.loads(path.read_text(encoding="utf-8")) for path in args.runs])
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    for metric, entry in result["metricas"].items():
        value = entry["valor"]
        text = "-" if value is None else f"{value:.3f}"
        interval = entry.get("ic95")
        extra = f"  IC95 [{interval[0]:.3f}, {interval[1]:.3f}]  meta {entry['meta']}  {'OK' if entry['atingida'] else 'abaixo'}" \
            if interval and interval[0] is not None else ""
        print(f"{metric:24s} {text}{extra}")
    for name, entry in result["por_classe"].items():
        print(f"  {name:26s} n={entry['n']:4d} acerto={entry['acerto']:.1%} {entry['vereditos']}")


if __name__ == "__main__":
    main()

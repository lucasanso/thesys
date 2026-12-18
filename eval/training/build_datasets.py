"""T-01 / T-02 / T-03: builds training sets from the TUNING side of the corpus only (never validation).

    python build_datasets.py ../corpus/data/cases-tuning.json [--teacher ajuste-r1.json] --out data/

- rerank.jsonl  (T-01): query = citing claim, positive = passage of the cited work that the NLI check accepted,
                negatives = other passages of the same work and of other works (hard negatives)
- verify.jsonl  (T-02): (passage, claim, label) with label entailment / neutral / contradiction from the
                transformation (sustentada -> entailment, contraditória -> contradiction, others -> neutral)
- distill.jsonl (T-03): the strong model's verdict on tuning cases, kept only when it equals the construction label
Prints the SHA-256 of each file: trained weights are stored under that hash (requisitos-nota-10 R-05).
"""
import argparse, hashlib, json, os, random

LABEL = {"sustentada": "entailment", "contraditória": "contradiction", "parcial": "neutral",
         "não sustentada": "neutral", "fora do escopo da fonte": "neutral"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases")
    parser.add_argument("--teacher", nargs="*", default=[])
    parser.add_argument("--out", default="data")
    args = parser.parse_args()
    cases = json.load(open(args.cases, encoding="utf-8"))
    if any(c.get("side") == "validation" for c in cases):
        raise SystemExit("Use só o conjunto de ajuste para treinar.")
    os.makedirs(args.out, exist_ok=True)
    rng = random.Random(7)
    passages = {}
    for case in cases:
        if case.get("passage") and case.get("doc"):
            passages.setdefault(case["doc"], set()).add(case["passage"])
    pool = [(doc, p) for doc, items in passages.items() for p in items]
    files = {}
    with open(os.path.join(args.out, "rerank.jsonl"), "w", encoding="utf-8") as rerank, \
            open(os.path.join(args.out, "verify.jsonl"), "w", encoding="utf-8") as verify:
        for case in cases:
            if case["label"] == "sustentada" and case.get("passage"):
                same = [p for p in passages[case["doc"]] if p != case["passage"]]
                other = [p for doc, p in rng.sample(pool, min(len(pool), 8)) if doc != case["doc"]]
                rerank.write(json.dumps({"query": case["claim"], "positive": case["passage"],
                                         "negatives": (same[:3] + other[:4])}, ensure_ascii=False) + "\n")
            if case.get("passage") and case["label"] in LABEL:
                verify.write(json.dumps({"premise": case["passage"], "hypothesis": case["claim"],
                                         "label": LABEL[case["label"]], "transform": case["transform"]},
                                        ensure_ascii=False) + "\n")
    files["rerank.jsonl"] = files["verify.jsonl"] = None
    if args.teacher:
        from_case = {c["id"]: c for c in cases}
        with open(os.path.join(args.out, "distill.jsonl"), "w", encoding="utf-8") as distill:
            for path in args.teacher:
                for row in json.load(open(path, encoding="utf-8")):
                    case = from_case.get(row.get("id"))
                    if case and case.get("passage") and row.get("verdict") == case["label"] and case["label"] in LABEL:
                        distill.write(json.dumps({"premise": case["passage"], "hypothesis": case["claim"],
                                                  "label": LABEL[case["label"]]}, ensure_ascii=False) + "\n")
        files["distill.jsonl"] = None
    for name in files:
        data = open(os.path.join(args.out, name), "rb").read()
        print(name, sum(1 for _ in data.splitlines()), "linhas  sha256", hashlib.sha256(data).hexdigest()[:16])


if __name__ == "__main__":
    main()

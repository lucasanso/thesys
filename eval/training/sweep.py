"""T-06: tunes retrieval thresholds and weights on the TUNING split only, by the lower bound of the interval.

    python sweep.py --project-name "..." --cases ../corpus/data/cases-tuning.json \
        --grid RAG_RERANK_MIN=0.55,0.65,0.75 RAG_RERANK_MARGIN=0.10,0.15,0.20 RERANK_TOP=12,20,30

Runs eval/runner/run_cases.py once per combination (inside the worker image) and prints the combination with the
best lower bound of accuracy, then macro-F1. The chosen values go to compose.wsl.yaml by hand, with the result
file in docs/resultados/.
"""
import argparse, itertools, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "backend"))


def main():
    from thesys.case_metrics import bootstrap, summary
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--grid", nargs="+", required=True)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    names, values = zip(*[(item.split("=")[0], item.split("=")[1].split(",")) for item in args.grid])
    results = []
    for combination in itertools.product(*values):
        env = dict(os.environ, **dict(zip(names, combination)))
        tag = "sweep-" + "-".join(f"{n}{v}" for n, v in zip(names, combination))
        out = os.path.join(HERE, "data", tag + ".json")
        subprocess.run([sys.executable, os.path.join(HERE, "..", "runner", "run_cases.py"), "--project-name",
                        args.project_name, "--cases", args.cases, "--out", out, "--split", "todos",
                        *(["--limit", str(args.limit)] if args.limit else [])], env=env, check=True)
        cases = json.load(open(out, encoding="utf-8"))
        point, (low, _) = summary(cases), bootstrap(cases, "acerto")
        results.append((low, point["macro_f1"], dict(zip(names, combination))))
        print(f"{dict(zip(names, combination))}: acerto {point['acerto']:.3f} (inf. {low:.3f}) macro-F1 {point['macro_f1']:.3f}",
              flush=True)
    best = max(results, key=lambda item: (item[0], item[1]))
    print("melhor:", best[2], f"limite inferior {best[0]:.3f}")


if __name__ == "__main__":
    main()

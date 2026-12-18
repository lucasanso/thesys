"""Runs labelled cases through the deep analysis (benchmark interno, externo e corpus R-01..R-04).

No fixed project id or path: everything comes from the command line. Runs inside the worker image:
    docker compose -p thesys-amd -f compose.yaml -f compose.wsl.yaml run --rm --no-deps \
      -e PYTHONPATH=/app -e PREWARM_MODELS=0 -v <repo>/eval:/eval worker \
      python -u /eval/runner/run_cases.py --project-name "Benchmark externo (PMC, acesso aberto)" \
      --cases /eval/external/cases.json --split ajuste --out /eval/resultados/ext-r1-ajuste.json

The split is by source document (thesys.case_metrics.split_side), so no article or paraphrase is on both sides.
--repeat N runs every case N times with the cache off to measure reproducibility (R-42).
"""
import argparse, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from thesys import case_metrics, deep_analysis, llm
from thesys.db import db
from thesys.worker import DEEP_VERSION


def project_id(conn, args):
    if args.project:
        return args.project
    row = conn.execute("SELECT id FROM projects WHERE name=? ORDER BY created DESC", (args.project_name,)).fetchone()
    if not row:
        sys.exit(f"Projeto não encontrado: {args.project_name}")
    return row[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project")
    parser.add_argument("--project-name")
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--split", choices=["ajuste", "validacao", "todos"], default="todos")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--threads", type=int, default=int(os.environ.get("THREADS", "16")))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    for case in cases:  # some generators returned {"5": "frase"} instead of the sentence
        if isinstance(case.get("claim"), dict):
            case["claim"] = next(iter(case["claim"].values()), "")
    if args.split != "todos" and not any("side" in c for c in cases):
        cases = [c for c in cases if case_metrics.split_side(c) == args.split]
    elif args.split != "todos":
        cases = [c for c in cases if c["side"] == {"ajuste": "tuning", "validacao": "validation"}[args.split]]
    cases = cases[:args.limit or None]
    with db() as conn:
        project = project_id(conn, args)
        rows = conn.execute("SELECT id,name,metadata FROM documents WHERE project=? AND kind='article' AND status='ready'",
                            (project,)).fetchall()
    corpus = [{"id": r[0], "name": r[1], "metadata": json.loads(r[2] or "{}")} for r in rows]
    by_name = {Path(d["name"]).stem: d["id"] for d in corpus}

    def document(value):
        if not value:
            return None
        return value if value in {d["id"] for d in corpus} else by_name.get(Path(value).stem)

    def one(case, run):
        claim = {"claim": case["claim"], "quote": case["claim"], "citation": case.get("citation", ""),
                 "location": {"page": 1}}
        expected = document(case.get("doc"))
        try:
            # A repetition reads nothing from the inference cache and stores nothing in it: its cache session is not
            # a chat session, so cached_response misses and save_response skips (R-42 measures fresh readings).
            with llm.chat_cache_scope(run.get("cache_scope")):
                result = deep_analysis.analyze_claim(run, claim)
        except Exception as failure:
            import traceback
            return {**case, "doc": expected, "error": type(failure).__name__,
                    "error_detail": traceback.format_exc(limit=-3)[-800:]}
        confidence = (result.get("confidence") or {}).get("score")
        return {**case, "doc": expected, "verdict": result.get("verdict"), "status": result.get("citation_status"),
                "docs": result.get("citation_documents") or [], "origin": result.get("citation_origin"), "library_match": result.get("library_match"),
                "confidence": confidence / 100 if isinstance(confidence, (int, float)) else None,
                "evidence_pages": [[e.get("document"), e.get("page")] for e in result.get("evidence") or []],
                # Signals kept for the calibrated decisor (thesys.decisor train).
                "result": {key: result.get(key) for key in ("verdict", "scope_match", "inference", "numeric_conflicts",
                                                            "numbers_to_review", "readings", "citation_status",
                                                            "confidence", "settled_by")}
                          | {"evidence": [{"document": e.get("document"), "chunk_id": e.get("chunk_id"),
                                          "quote": (e.get("quote") or "")[:600]} for e in result.get("evidence") or []],
                             # For the attribution threshold sweep (T-06) and the analysis of judgment errors.
                             "attribution_score": result.get("attribution_score"),
                             "rationale": (result.get("rationale") or "")[:600]}}

    for repetition in range(args.repeat):
        tag = f"{args.out.stem}-{repetition}" if args.repeat > 1 else args.out.stem
        run = {"id": "benchmark-" + tag + (f"-{time.time_ns()}" if args.repeat > 1 else ""), "project": project,
               "corpus": corpus, "bibliography": "", "prompt": DEEP_VERSION,
               "scope": {"language": "pt", "mode": "deep", "profile": "padrao"},
               **({"cache_scope": f"repeticao-{tag}-{time.time_ns()}"} if args.repeat > 1 else {})}
        started = time.time()
        with ThreadPoolExecutor(args.threads) as pool:
            out = list(pool.map(lambda c: one(c, run), cases))
        path = args.out.with_name(tag + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        point = case_metrics.summary(out)
        print(f"{tag}: n={point['n']} acerto={point['acerto']:.1%} macro-F1={point['macro_f1']:.3f} "
              f"indeterminadas={point['indeterminadas']:.1%} erros={sum('error' in c for c in out)} "
              f"em {time.time() - started:.0f} s", flush=True)


if __name__ == "__main__":
    main()

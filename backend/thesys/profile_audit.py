"""Profile a repeatable synthetic audit against an isolated, representative library."""
import argparse
import json
import os
from pathlib import Path
from statistics import quantiles
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from . import api, db, llm, worker
from .retrieval import chunks

TEXT = "O estudo acompanhou participantes adultos e registrou os resultados em todas as etapas do protocolo."


def profile(project, paragraphs, articles=188, latency=0):
    with TemporaryDirectory(prefix="thesys-profile-") as directory, patch.object(db, "DATA", Path(directory)), patch.dict(
        os.environ, {"LLM_BASE_URL": "https://profile.invalid/v1", "LLM_API_KEY": "simulacao",
                     "LLM_MODEL": "perfil", "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0",
                     "QDRANT_URL": "", "RERANKER_MODEL": "", "NLI_MODEL": ""},
    ):
        db.initialize()
        with db.db() as conn:
            conn.execute("INSERT INTO projects(id,owner,name,consent) VALUES (?,'profile','Perfil',1)", (project,))
            corpus = []
            for index in range(articles):
                document = f"perfil-artigo-{index}"
                meta = {"authors": f"Autor{index}", "year": 2022, "title": f"Protocolo {index}"}
                text = f"{TEXT} Grupo {index}."
                conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status,metadata) VALUES (?,?, 'article','txt',?,?,'ready',?)",
                             (document, project, document, document, db.dump(meta)))
                conn.execute("INSERT INTO pages VALUES (?,1,?,NULL,0)", (document, text))
                for chunk in chunks([{"number": 1, "text": text, "review": False}]):
                    key = db.identifier()
                    conn.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", (key, document, *chunk))
                    conn.execute("INSERT INTO lexical VALUES (?,?,?)", (key, project, chunk[-1]))
                corpus.append({"id": document, "name": document, "metadata": meta})
            thesis = "perfil-tese"
            # Alternate cited findings and broad searches with overlapping candidates.
            blocks = [" ".join(f"Grupo {index * 8 + number}: {TEXT.removesuffix('.')}" +
                               (f" (Autor{index * 8 + number}, 2022)." if number % 2 == 0 else ".")
                               for number in range(8)) for index in range(paragraphs)]
            text = "\n\n".join(blocks)
            conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status) VALUES (?,?,'thesis','txt',?,?,'ready')",
                         (thesis, project, thesis, thesis))
            conn.execute("INSERT INTO pages VALUES (?,1,?,NULL,0)", (thesis, text))
            parts, bibliography = worker.split_thesis(db.document_pages(conn, thesis), {})
            run = api.save_audit(conn, project, thesis, {}, parts, bibliography, corpus, llm.PROMPT_VERSION, None, "")["id"]

        def complete(**request):
            if latency:
                import time
                time.sleep(latency)
            data = json.loads(request["messages"][-1]["content"])
            if "thesis_excerpt" in data:
                response = {"claims": [{"first_span": span["id"], "last_span": span["id"], "citation": "",
                                       "claim": span["text"]} for span in data["thesis_excerpt"]]}
            else:
                rows = data.get("sources") or data.get("cited_evidence")
                response = {"verdict": "sustentada", "rationale": "A passagem documenta o acompanhamento.",
                            "recommendation": "", "needs_review": False, "issue_types": [], "missing_information": [], "parts": [],
                            "evidence": [{"chunk_id": rows[0]["chunk_id"], "quote": TEXT}],
                            "scope_checks": {"population": "direto", "measure": "direto", "conditions": "direto", "result_form": "outro"}}
            return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=20, completion_tokens=12),
                                   choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(response)))])

        started = perf_counter()
        with patch.object(llm, "OpenAI", return_value=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))):
            worker.process_once()
        elapsed = perf_counter() - started
        with db.db() as conn:
            state = conn.execute("SELECT status,error FROM audits WHERE id=?", (run,)).fetchone()
            rows = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM results WHERE audit=?", (run,))]
            usage = conn.execute("SELECT count(*) FROM usage WHERE run=?", (run,)).fetchone()[0]
        if state["status"] not in {"completed", "concluida_com_pendencias"}:
            raise RuntimeError(state["error"] or state["status"])
        totals = {}
        samples = []
        for row in rows:
            elapsed_claim = 0.
            for name, value in row.get("timings", {}).items():
                stage = totals.setdefault(name, {"s": 0., "n": 0})
                stage["s"] += value["s"]
                stage["n"] += value["n"]
                if not value.get("shared"):
                    elapsed_claim += value["s"]
            samples.append(elapsed_claim)
        return {"fixture": "sintética lexical", "paragraphs": paragraphs, "articles": len(corpus),
                "claims": len(rows), "llm_calls": usage, "simulated_latency": latency, "active_seconds": elapsed,
                "claim_p95_seconds": quantiles(samples, n=20, method="inclusive")[-1] if len(samples) > 1 else None,
                "timings": totals}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", help="Identificador para a execução isolada, sem carregar dados do projeto.")
    parser.add_argument("--paragraphs", type=int, default=5)
    parser.add_argument("--articles", type=int, default=188)
    parser.add_argument("--latency", type=float, default=.01)
    args = parser.parse_args()
    if not 1 <= args.paragraphs <= 100 or not 1 <= args.articles <= 5000 or not 0 <= args.latency <= 10:
        parser.error("Informe um tamanho de amostra e uma latência válidos.")
    print(json.dumps(profile(args.project, args.paragraphs, args.articles, args.latency), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

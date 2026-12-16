"""Relatório de uma análise para diagnóstico: resultados, motivos, falhas do modelo, tempos e erros do log.

Uso:
    python -m thesys.run_report --list            # análises recentes, com id
    python -m thesys.run_report --latest          # relatório da análise mais recente
    python -m thesys.run_report --audit ID

O relatório é gravado em THESYS_DATA/reports/<id>.md e impresso na tela. Ele não inclui chaves de API nem o
endereço do provedor; inclui trechos curtos das afirmações (até 160 caracteres) para dar contexto aos erros.
"""
import argparse
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from statistics import mean, median

from .db import DATA, db
from .runlog import entries

CONFIG = ("LLM_MODEL", "LLM_CLAIMS_MODEL", "LLM_RESPONSE_MODE", "LLM_SUPPORTS_STRICT_SCHEMA", "LLM_MAX_OUTPUT",
          "LLM_MAX_INPUT", "LLM_REWRITE_CLAIMS", "EMBEDDING_MODEL", "RERANKER_MODEL", "RERANK_TOP", "NLI_MODEL",
          "NLI_FILE", "QDRANT_URL")
PAYLOAD = re.compile(r"\{.*\}\s*$")


def short(text, size=160):
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[:size - 1] + "…"


def version():
    if os.environ.get("THESYS_VERSION"):
        return os.environ["THESYS_VERSION"]
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=5, cwd=os.path.dirname(__file__)).stdout.strip() or "desconhecida"
    except (OSError, subprocess.SubprocessError):
        return "desconhecida"


def recent(limit=15):
    with db() as conn:
        return conn.execute("""SELECT a.id, a.status, a.created, a.updated, d.name,
                                      (SELECT count(*) FROM results r WHERE r.audit=a.id) AS results
                               FROM audits a JOIN documents d ON d.id=a.document
                               ORDER BY a.created DESC LIMIT ?""", (limit,)).fetchall()


def structured(entry):
    match = PAYLOAD.search(entry.get("message", ""))
    if not match:
        return None
    try:
        return json.loads(match[0])
    except ValueError:
        return None


def report(audit):
    with db() as conn:
        run = conn.execute("SELECT a.*, d.name FROM audits a JOIN documents d ON d.id=a.document WHERE a.id=?",
                           (audit,)).fetchone()
        if not run:
            raise SystemExit(f"Análise {audit} não encontrada. Use --list.")
        results = [json.loads(row["payload"]) for row in
                   conn.execute("SELECT payload FROM results WHERE audit=? ORDER BY part", (audit,))]
        usage = conn.execute("""SELECT step, status, count(*) AS calls, sum(input) AS input, sum(output) AS output,
                                       avg(latency) AS latency, sum(cost) AS cost
                                FROM usage WHERE run=? GROUP BY step, status ORDER BY step""", (audit,)).fetchall()
        corpus = json.loads(run["corpus"] or "[]")
        documents = {row["id"]: row for row in conn.execute(
            "SELECT id, name, status FROM documents WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps([item["id"] if isinstance(item, dict) else item for item in corpus]),))}
    scope = {key: value for key, value in json.loads(run["scope"] or "{}").items()
             if key not in {"bibliography", "citation_choices", "context"}}
    out = [f"# Relatório da análise {audit}", "",
           f"- Documento: {run['name']}", f"- Status: {run['status']}"
           + (f" · erro: {run['error']} ({run['error_code']})" if run["error"] else ""),
           f"- Criada: {run['created']} · atualizada: {run['updated']}",
           f"- Versão do código: {version()}", f"- Escopo: {json.dumps(scope, ensure_ascii=False)}",
           f"- Artigos na análise: {len(corpus)}"
           + (f" · não prontos: {sum(1 for row in documents.values() if row['status'] != 'ready')}" if documents else ""),
           "", "## Configuração", ""]
    for key in CONFIG:
        value = os.environ.get(key)
        if key == "QDRANT_URL":
            value = "configurada" if value else None
        out.append(f"- {key}: {value if value is not None else '(padrão)'}")

    verdicts = Counter(item.get("verdict") for item in results)
    out += ["", "## Resultados", "", f"- Total: {len(results)}",
            "- Classes: " + ", ".join(f"{key} {value}" for key, value in verdicts.most_common())]
    groups = {
        "Motivos de indeterminação": Counter(item.get("reason_code") or "(sem código)" for item in results
                                             if item.get("verdict") == "indeterminada"),
        "Situação das citações": Counter(item.get("citation_status") or "(não avaliada)" for item in results),
        "Status de extração": Counter(item.get("extraction_status") or "ok" for item in results),
        "Falhas de extração": Counter(item["extraction_issue"] for item in results if item.get("extraction_issue")),
        "Risco de possível alucinação": Counter(item.get("hallucination_risk") or "nenhum" for item in results),
    }
    for title, counter in groups.items():
        if counter:
            out.append(f"- {title}: " + ", ".join(f"{key} {value}" for key, value in counter.most_common()))
    out.append(f"- Sem evidência: {sum(1 for item in results if not item.get('evidence'))}")

    examples = defaultdict(list)
    for item in results:
        if item.get("verdict") == "sustentada" and item.get("evidence"):
            continue
        key = item.get("reason_code") or item.get("extraction_issue") or item.get("verdict")
        if len(examples[key]) < 3:
            examples[key].append(item)
    if examples:
        out += ["", "## Exemplos por problema (até 3 de cada)", ""]
        for key, items in examples.items():
            out.append(f"### {key}")
            for item in items:
                out.append(f"- p. {item.get('location', {}).get('page')} · citação: {short(item.get('citation'), 60) or '—'}"
                           f" · {item.get('citation_status') or '—'}")
                out.append(f"  - afirmação: {short(item.get('claim'))}")
                out.append(f"  - justificativa: {short(item.get('rationale'), 300)}")
            out.append("")

    if usage:
        out += ["## Chamadas ao modelo", "", "| etapa | status | chamadas | entrada | saída | latência média (ms) |",
                "|---|---|---|---|---|---|"]
        for row in usage:
            out.append(f"| {row['step']} | {row['status']} | {row['calls']} | {row['input']} | {row['output']} | "
                       f"{int(row['latency'] or 0)} |")
        out.append(f"\nCusto estimado: US$ {sum(row['cost'] or 0 for row in usage):.4f}")

    lines = list(entries(audit))
    timings, events, finishes = [], Counter(), Counter()
    for entry in lines:
        data = structured(entry) or {}
        message = entry["message"]
        if message.startswith("Claim timing"):
            timings.append(data)
        elif message.startswith("Extraction"):
            events.update(data.get("issues") or {})
        elif message.startswith("LLM ") and data.get("finish_reason"):
            finishes[f"{data.get('step')}:{data['finish_reason']}"] += 1
    out += ["", "## Log de execução", ""]
    if not lines:
        out.append("Nenhuma linha no log persistente para esta análise (análise anterior ao log ou worker antigo).")
    else:
        out.append(f"- Linhas: {len(lines)} · avisos: {sum(e['level'] == 'WARNING' for e in lines)}"
                   f" · erros: {sum(e['level'] in {'ERROR', 'CRITICAL'} for e in lines)}")
        if timings:
            totals = [item.get("total_s", 0) for item in timings]
            rerank = [item.get("rerank", {}).get("s", 0) for item in timings if isinstance(item.get("rerank"), dict)]
            nli = [item.get("nli", {}).get("s", 0) for item in timings if isinstance(item.get("nli"), dict)]
            out.append(f"- Tempo por afirmação: média {mean(totals):.1f} s · mediana {median(totals):.1f} s · "
                       f"máximo {max(totals):.1f} s · {len(totals)} afirmações")
            if rerank:
                out.append(f"- Reranqueamento: média {mean(rerank):.1f} s por afirmação")
            if nli:
                out.append(f"- Inferência local: média {mean(nli):.1f} s por afirmação")
        if events:
            out.append("- Problemas na extração: " + ", ".join(f"{k} {v}" for k, v in events.most_common()))
        if finishes:
            out.append("- Fim das respostas do modelo: " + ", ".join(f"{k} {v}" for k, v in finishes.most_common()))
        problems = [e for e in lines if e["level"] in {"WARNING", "ERROR", "CRITICAL"}]
        if problems:
            out += ["", "### Avisos e erros (últimos 40)", "", "```"]
            for entry in problems[-40:]:
                out.append(f"{entry['time']} {entry['level']} {entry['logger']}: {short(entry['message'], 400)}")
                if entry.get("traceback"):
                    out.append(entry["traceback"].rstrip()[-2500:])
            out.append("```")
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--audit")
    group.add_argument("--latest", action="store_true")
    group.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        for row in recent():
            print(f"{row['id']}  {row['status']:<10} {row['created']}  {row['results']:>4} resultados  {row['name']}")
        return
    audit = args.audit
    if args.latest:
        rows = recent(1)
        if not rows:
            raise SystemExit("Nenhuma análise encontrada.")
        audit = rows[0]["id"]
    text = report(audit)
    folder = DATA / "reports"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f"{audit}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Relatório gravado em {path}")


if __name__ == "__main__":
    main()

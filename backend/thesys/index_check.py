"""Diagnóstico do índice de busca: confere, artigo por artigo, se SQLite, busca lexical e Qdrant estão completos.

Uso (com o worker parado ou não, é só leitura):
    python -m thesys.index_check [--project ID] [--audit ID]
"""
import argparse
import json
import os
from collections import Counter

from .library import SOURCE_KIND_SQL
from .db import db
from .retrieval import COLLECTION, EMBEDDING, REFERENCES, semantic_ids, vector_client


def qdrant_counts(project, documents):
    if not os.environ.get("QDRANT_URL"):
        return None, "QDRANT_URL não configurada: a busca usa só o índice lexical."
    from qdrant_client import models
    try:
        client = vector_client()
        if not client.collection_exists(COLLECTION):
            others = [item.name for item in client.get_collections().collections]
            return None, (f"A coleção {COLLECTION} (modelo {EMBEDDING}) não existe. Coleções no Qdrant: {others}. "
                          "Rode python -m thesys.reindex.")
        counts = {}
        for document in documents:
            counts[document] = client.count(COLLECTION, exact=True, count_filter=models.Filter(must=[
                models.FieldCondition(key="project", match=models.MatchValue(value=project)),
                models.FieldCondition(key="document", match=models.MatchValue(value=document))])).count
        return counts, ""
    except Exception as error:
        return None, f"Qdrant inacessível: {type(error).__name__}: {error}"


def probe(project, document, rows):
    """Busca pelo próprio texto de alguns trechos: um índice sadio devolve o trecho entre os primeiros."""
    hits = 0
    for row in rows:
        try:
            # Chunks overlap, so a neighbour may outrank the probed one; the whole passage and ten slots avoid
            # flagging a healthy index.
            found = semantic_ids(project, row["text"][:1500], [document], 10)
        except Exception:
            return None
        hits += row["id"] in found
    return hits


def check_project(project, out):
    with db() as conn:
        documents = conn.execute(f"""SELECT id, name, status, error, metadata FROM documents
                                    WHERE project=? AND kind IN {SOURCE_KIND_SQL} ORDER BY name""", (project,)).fetchall()
        stats = {}
        for doc in documents:
            pages = conn.execute("SELECT number, review, length(text) AS size, text FROM pages WHERE document=?",
                                 (doc["id"],)).fetchall()
            chunks = conn.execute("SELECT id, page, text FROM chunks WHERE document=? ORDER BY page, start",
                                  (doc["id"],)).fetchall()
            lexical = conn.execute("SELECT count(*) FROM lexical WHERE project=? AND id IN "
                                   "(SELECT id FROM chunks WHERE document=?)", (project, doc["id"])).fetchone()[0]
            stats[doc["id"]] = (pages, chunks, lexical)
    counts, warning = qdrant_counts(project, [doc["id"] for doc in documents])
    if warning:
        out.append("  ! " + warning)
    problems = Counter()
    for doc in documents:
        pages, chunks, lexical = stats[doc["id"]]
        issues = []
        if doc["status"] != "ready":
            issues.append(f"status {doc['status']}" + (f" ({doc['error']})" if doc["error"] else ""))
        review = sum(page["review"] for page in pages)
        empty = sum(page["size"] < 200 for page in pages)
        if not chunks:
            issues.append("nenhum trecho indexado")
        if pages and review / len(pages) > 0.3:
            issues.append(f"{review}/{len(pages)} páginas marcadas para revisão (a evidência delas não conta "
                          "para a confiança e a análise profunda as ignora)")
        if pages and empty / len(pages) > 0.3:
            issues.append(f"{empty}/{len(pages)} páginas quase sem texto (PDF escaneado sem OCR?)")
        if chunks:
            last = max(row["page"] for row in chunks)
            cut = next((page["number"] for page in sorted(pages, key=lambda p: p["number"])
                        if REFERENCES.search(page["text"])), None)
            if len(pages) >= 4 and last < 0.5 * len(pages):
                issues.append(f"trechos só até a página {last} de {len(pages)}"
                              + (f": a página {cut} tem um título 'Referências' que encerra a indexação" if cut else ""))
        if lexical != len(chunks):
            issues.append(f"índice lexical com {lexical} de {len(chunks)} trechos")
        if counts is not None and counts.get(doc["id"], 0) != len(chunks):
            issues.append(f"Qdrant com {counts.get(doc['id'], 0)} de {len(chunks)} vetores")
        if counts and chunks and counts.get(doc["id"]):
            sample = [chunks[i] for i in sorted({0, len(chunks) // 2, len(chunks) - 1})]
            hits = probe(project, doc["id"], sample)
            if hits is not None and hits < len(sample):
                issues.append(f"busca vetorial achou {hits} de {len(sample)} trechos pelo próprio texto "
                              "(vetores de outro modelo? rode o reindex)")
        title = json.loads(doc["metadata"] or "{}").get("title") or doc["name"]
        mark = "OK " if not issues else "!! "
        out.append(f"  {mark}{title[:70]} · {len(pages)} pág. · {len(chunks)} trechos")
        for issue in issues:
            out.append("       - " + issue)
            problems[issue.split(" ")[0]] += 1
    return len(documents), problems


def check_audit(audit, out):
    with db() as conn:
        rows = conn.execute("SELECT payload FROM results WHERE audit=?", (audit,)).fetchall()
    results = [json.loads(row["payload"]) for row in rows]
    verdicts = Counter(item.get("verdict") for item in results)
    empty = [item for item in results if not item.get("evidence")]
    review_only = [item for item in results if item.get("evidence")
                   and all(e.get("review_required") for e in item["evidence"])]
    reasons = Counter(item.get("reason_code") or item.get("verdict") for item in empty)
    out.append(f"Análise {audit}: {len(results)} resultados · {dict(verdicts)}")
    out.append(f"  sem nenhuma evidência: {len(empty)} · motivos: {dict(reasons.most_common())}")
    out.append(f"  com evidência só de páginas em revisão (confiança insuficiente): {len(review_only)}")
    uncited = sum(item.get("citation_status") == "sem citação" for item in empty)
    if uncited:
        out.append(f"  {uncited} dos resultados sem evidência são afirmações sem citação.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project")
    parser.add_argument("--audit", help="Resume também os resultados sem evidência de uma análise.")
    args = parser.parse_args()
    out = [f"Modelo de embeddings: {EMBEDDING} · coleção {COLLECTION}"]
    with db() as conn:
        projects = [args.project] if args.project else [row[0] for row in conn.execute("SELECT id FROM projects")]
    for project in projects:
        out.append(f"Projeto {project}")
        total, problems = check_project(project, out)
        out.append(f"  {total} artigos, {sum(problems.values())} problemas")
    if args.audit:
        check_audit(args.audit, out)
    print("\n".join(out))


if __name__ == "__main__":
    main()

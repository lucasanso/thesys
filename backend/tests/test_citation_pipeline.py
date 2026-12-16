import pymupdf

from thesys import benchmark, db, judgment, retrieval
from thesys.citations import bibliography_catalog, bibliography_coverage, citation_attribution, resolve_sources
from thesys.pdf import article_metadata, layout_features
from thesys.segmentation import excerpt_spans, split_thesis


def test_pdf_metadata_prefers_publication_and_identifies_byline():
    text = ("Recuperação após treino auditivo\nMaria de Souza; João van der Waals\n"
            "Recebido em 2018\nAceito em 2019\nPublicado em 2021\n© 2020\nResumo")
    assert article_metadata({"author": "Admin"}, text) == {
        "title": "Recuperação após treino auditivo", "authors": "Maria de Souza; João van der Waals",
        "doi": None, "year": 2021,
    }


def test_layout_extracts_superscripts_without_modifying_offsets():
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((45, 75), "O desempenho dos participantes melhorou", fontsize=11)
        page.insert_text((248, 70), "2", fontsize=7)
        blocks = page.get_text("blocks", sort=True)
        text = "\n\n".join(block[4].strip() for block in blocks if block[6] == 0)
        hints = layout_features(page, blocks)
    assert len(hints["superscripts"]) == 1
    marker = hints["superscripts"][0]
    assert text[marker["start"]:marker["end"]] == "2"


def test_numbered_notes_shorthand_and_apud_have_their_correct_source():
    text = ("1.2 Resultados principais\n\n"
            "O desempenho aumentou¹ de maneira consistente.\n\n"
            "A medida também foi replicada (ibid.).\n\n"
            "O achado foi observado antes (Souza, 1988 apud Lima, 2020).\n\n"
            "Outra equipe confirmou o achado (Lima, op. cit.).\n\n"
            "1 Silva (2018), estudo de avaliação.\n\n"
            "Referências\nLima, J. Resultados replicados. 2020.")
    note = text.index("1 Silva")
    page = {"number": 1, "review": False, "text": text, "features": {"footnotes": [
        {"number": 1, "start": note, "end": note + len("1 Silva (2018), estudo de avaliação."),
         "text": "Silva (2018), estudo de avaliação."},
    ]}}
    parts, bibliography = split_thesis([page], {})
    assert not any(part["text"].startswith("1 Silva") for part in parts)
    rows = [citation_attribution(part, first, last) for part in parts if not part.get("content_start")
            for first, last in excerpt_spans(part["text"]).values()]
    assert [row["citation"] for row in rows] == ["Silva (2018)", "Silva (2018)", "(Souza, 1988 apud Lima, 2020)",
                                                "(Souza, 1988 apud Lima, 2020)"]
    assert rows[0]["citation_location"]["start"] == note
    corpus = [{"id": "secondary", "metadata": {"authors": "Lima, J.", "year": 2020, "title": "Resultados replicados"}}]
    assert resolve_sources(rows[2]["citation"], bibliography_catalog(bibliography, corpus), corpus) == (["secondary"], [])


def test_numbered_coverage_and_author_initials_distinguish_homonyms():
    corpus = [
        {"id": "a", "metadata": {"authors": "P. van der Waals", "title": "Aprendizagem de adultos", "year": 2020}},
        {"id": "b", "metadata": {"authors": "S. van der Waals", "title": "Outro ensaio", "year": 2020}},
    ]
    bibliography = "[1] P. van der Waals. Aprendizagem de adultos.\n2020.\n[2] Costa, 2017. Sem PDF."
    catalog = bibliography_catalog(bibliography, corpus)
    assert bibliography_coverage(catalog)["library_coverage"] == {"available": 1, "ambiguous": 0, "unavailable": 1}
    assert resolve_sources("P. van der Waals (2020)", [], corpus) == (["a"], [])
    assert resolve_sources("van der Waals (2020)", [], corpus)[1]
    assert resolve_sources("[1]", catalog, corpus) == (["a"], [])


def test_toc_does_not_end_index_and_search_text_has_adjoining_context():
    pages = [{"number": 1, "text": "Sumário\nReferências\n16\n\n1.2 Métodos de estudo\nO resultado continuou", "review": False},
             {"number": 2, "text": "nas amostras avaliadas em seguida.", "review": False},
             {"number": 3, "text": "Referências\n[1] Artigo publicado em 2020.", "review": False}]
    rows = [("chunk" + str(index), "article", *chunk) for index, chunk in enumerate(retrieval.chunks(pages))]
    assert {row[2] for row in rows} == {1, 2}
    texts = list(retrieval.index_texts(rows, {"title": "Ensaio", "authors": "Silva"}, pages))
    assert "Silva" in texts[-1] and "O resultado continuou" in texts[-1]
    assert "amostras avaliadas" not in rows[-2][-1] and "amostras avaliadas" in texts[-2]


def test_unrestricted_search_stems_and_diversifies_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    db.initialize()
    with db.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name) VALUES ('p','u','Projeto')")
        for document, count in (("large", 8), ("small", 1)):
            conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status)
                            VALUES (?,'p','article','pdf',?,?,'ready')""", (document, document, document))
            for index in range(count):
                text = "O ensaio demonstrou como inibir a resposta observada."
                key = f"{document}-{index}"
                number = index + 1
                conn.execute("INSERT INTO pages VALUES (?,?,?,NULL,0)", (document, number, text))
                conn.execute("INSERT INTO chunks VALUES (?,?,?,'Texto',0,?,?)", (key, document, number, len(text), text))
                conn.execute("INSERT INTO lexical VALUES (?,'p',?)", (key, text))
    rows = retrieval.retrieve("p", "inibição", ["large", "small"], candidate_limit=4, limit=3, unrestricted=True)
    assert {row["document"] for row in rows} == {"large", "small"}
    assert all("inibir" in row["text"] for row in rows)
    with db.db() as conn:
        corpus = db.dump([{"id": "large"}, {"id": "small"}])
        conn.execute("""INSERT INTO audits(id,project,document,scope,corpus,bibliography,model,prompt,status,total)
                        VALUES ('run','p','large','{}',?,'','','','completed',1)""", (corpus,))
        finding = {"claim": "Houve inibição da resposta.", "quote": "A resposta foi inibida.",
                   "location": {"page": 1}, "citation_origin": "inferida_rag", "verdict": "sustentada"}
        conn.execute("INSERT INTO results(audit,claim_id,part,payload) VALUES ('run','claim',0,?)", (db.dump(finding),))
    measured = benchmark.run_benchmark("p", {"audit": "run", "cases": [
        {"group": "tese", "language": "pt", "type": "efeito", "claim": "Houve inibição da resposta.",
         "target": {"page": 1, "quote": "A resposta foi inibida."}, "verdict": "sustentada", "citation_origin": "inferida_rag",
         "cited_documents": [], "evidence": [{"document": "small", "page": 1}]},
    ]})
    assert measured["overall"]["metrics"]["recall_at_8"]["value"] == 1
    assert measured["overall"]["stages"]["claim_extracted"]["rate"] == 1
    assert measured["overall"]["stages"]["citation_detected"]["rate"] == 1


def test_confidence_gate_compares_articles_and_keeps_the_best_passage_per_article(monkeypatch):
    monkeypatch.setenv("RAG_RERANK_MIN", ".65")
    monkeypatch.setenv("RAG_RERANK_MARGIN", ".15")
    rows = [{"document": "a", "rerank_score": .95}, {"document": "a", "rerank_score": .92},
            {"document": "b", "rerank_score": .7}]
    assert judgment.score_candidates("q", rows)[0] == "a"
    assert judgment.score_candidates("q", [*rows, {"document": "b", "rerank_score": .9}])[0] is None
    assert judgment.score_candidates("q", [{"document": "a", "rerank_score": .6}])[0] is None

"""Regressions found with real material, reproduced with invented names, titles and journals.

They cover front-page layouts of common publishers in English and Portuguese, a reference list with a stray number,
author-date citations naming the first author, duplicate copies of an article and references merged by extraction.
"""
from thesys.citations import bibliography_catalog, numbered_entries, resolve_sources
from thesys.pdf import article_metadata, byline
from thesys.reindex import merge_metadata


def article(key, authors, year, title="", doi=None, **extra):
    return {"id": key, "metadata": {"authors": authors, "year": year, "title": title, "doi": doi, **extra}}


def test_byline_strips_affiliation_marks_of_each_publisher_style():
    assert byline("Ana Beta a,b, Carla Dias c, Edu Faria a,b,*") == ["Ana Beta", "Carla Dias", "Edu Faria"]
    assert byline("Gil Hora d,e,⁎, Ivo Jota a,b,**") == ["Gil Hora", "Ivo Jota"]
    assert byline("E. Lumo & R. Varo & M. A. Teno &") == ["E. Lumo", "R. Varo", "M. A. Teno"]
    assert byline("JOANA K. QUELL1, MARCOS VEIGA2,3") == ["JOANA K. QUELL", "MARCOS VEIGA"]
    assert byline("Lia Mota!, Nina Ouro’, Paulo Quil?") == ["Lia Mota", "Nina Ouro", "Paulo Quil"]
    assert byline("Rita SalesI; Bruno TavaresII") == ["Rita Sales", "Bruno Tavares"]
    assert byline("Dan Ruiz, BA, and Sara Pons, PhD") == ["Dan Ruiz", "Sara Pons"]
    assert byline("Maria de Souza; João van der Waals") == ["Maria de Souza", "João van der Waals"]


def test_byline_rejects_labels_journals_and_affiliations():
    for line in ("ARTIGO ORIGINAL", "Original Article", "Position Statement", "Public Access Author Manuscript",
                 "Department of Physiology, University of Somewhere", "Revista Brasileira de Exemplos 12(3)",
                 "C. Lumo & the Example Project Consortium", "Received 2 May 2020; accepted 9 June 2020"):
        assert byline(line) == [], line


def test_metadata_ignores_editors_masthead_and_junk_embedded_title():
    front = ("Journal of Invented Studies 41 (2021) 101-109\nContents lists available at ScienceDirect\n"
             "Journal of Invented Studies\nOriginal article\n"
             "Walking speed and daily routines in rural\nolder workers\n"
             "Tomas Ferreira a,b, Ilse Marke c, Ruth Norval a,*\n"
             "a Department of Movement, Invented University, Lisbon\nReceived 3 March 2020\nAbstract\nText.")
    meta = article_metadata({"title": "Microsoft Word - manuscrito_final_v3.docx"}, front)
    assert meta["authors"] == "Tomas Ferreira; Ilse Marke; Ruth Norval"
    assert meta["title"] == "Walking speed and daily routines in rural older workers"
    assert meta["year"] == 2021

    frontiers = ("TYPE Original Research\nPUBLISHED 05 August 2024\nDOI 10.1234/inv.2024.1\nEDITED BY\n"
                 "Paula Vento,\nUniversity of Elsewhere, Chile\nREVIEWED BY\nOtto Lamas,\nInvented Institute, Peru\n"
                 "Sleep and memory in shift workers\nLuisa Corte1 and Mateo Prado2*\n1 School of Health, Invented University\n"
                 "Abstract")
    meta = article_metadata({}, frontiers)
    assert meta["authors"] == "Luisa Corte; Mateo Prado"


def test_single_title_fragment_is_not_taken_for_an_author():
    front = "Revista de Casos 7 (2016) 1-4\nLessons From the\nVery Old\nResumo\nTexto."
    assert article_metadata({}, front)["authors"] == ""
    single = "Notas sobre o cuidado domiciliar\nHelena Bastos\nFaculdade de Enfermagem, Universidade Inventada\nResumo"
    assert article_metadata({}, single)["authors"] == "Helena Bastos"


def test_metadata_prefers_issue_year_and_keeps_the_online_year():
    front = ("Studies in Invented Medicine 2019; 48: 16–31\nPublished electronically 24 September 2018\n"
             "Guidelines on invented measures\nCLARA VOSS1, PEDRO LIMA2\nAbstract")
    meta = article_metadata({}, front)
    assert meta["year"] == 2019 and meta["years"] == [2018, 2019]
    corpus = [article("a", meta["authors"], meta["year"], meta["title"], years=meta["years"])]
    assert resolve_sources("(Voss et al., 2018)", "", corpus)[0] == ["a"]
    assert resolve_sources("(Voss et al., 2019)", "", corpus)[0] == ["a"]


def test_stray_number_does_not_turn_an_author_date_list_into_a_numbered_one():
    references = ("ALVES, R.; DIAS, M. Primeiro estudo inventado. Revista X, v. 1, p. 1-9, 2020.\n \n"
                  "BRITO, L. et al. Second invented study. Journal Y, v. 3, 2021.\n0421. \n"
                  "CASTRO, P. Terceiro estudo inventado. Revista Z, 2019.\n")
    assert numbered_entries(references) == []
    assert len(bibliography_catalog(references)) == 3
    stray_one = references.replace("0421. ", "1. ") + "DUARTE, F. Quarto estudo. 2018.\nEVORA, G. Quinto estudo. 2017.\n"
    assert numbered_entries(stray_one) == []
    numbered = "1. Alves R. Study one. 2020.\n2. Brito L. Study two. 2021.\n3. Castro P. Study three. 2019.\n"
    assert [match[2] for match in numbered_entries(numbered)] == ["1", "2", "3"]


def test_et_al_citation_prefers_the_first_author():
    corpus = [article("first", "Mei Chen; Ana Lopes; Rui Neto", 2014), article("middle", "Paulo Wu; Lia Chen; Ivo Sa", 2014)]
    assert resolve_sources("(Chen et al., 2014)", "", corpus) == (["first"], [])


def test_two_copies_of_the_same_article_resolve_to_one_source():
    title = "Physical activity in invented cohorts"
    corpus = [article("copy-b", "Iris Dano; Leo Faro", 2021, title), article("copy-a", "Iris Dano; Leo Faro", 2021, title)]
    assert resolve_sources("(Dano et al., 2021)", "", corpus) == (["copy-a"], [])


def test_merged_reference_does_not_link_another_authors_doi():
    references = ("SOUTO, Elena et al. Invented microbiome study. Journal Q, 2021.\n"
                  "Invented cohort protocol. J Inv Sci. 2014. doi:10.1000/inv.2014.7\n")
    corpus = [article("other", "Stella Gruber; Kai Mendes", 2014, "Invented cohort protocol", doi="10.1000/inv.2014.7")]
    assert resolve_sources("(Souto et al., 2021)", references, corpus)[0] == []


def test_metadata_refresh_keeps_fields_the_researcher_edited():
    stored = {"title": "Título corrigido", "authors": "", "year": 1980, "edited": ["title"]}
    found = {"title": "Extracted title", "authors": "Ana Beta; Caio Dias", "year": 2021, "years": [2020, 2021]}
    assert merge_metadata(stored, found) == {**stored, "authors": "Ana Beta; Caio Dias", "years": [2020, 2021]}
    replaced = merge_metadata(stored, found, replace=True)
    assert replaced["title"] == "Título corrigido" and replaced["year"] == 2021 and replaced["authors"] == "Ana Beta; Caio Dias"
    assert merge_metadata({**stored, "edited": ["year"]}, found, replace=True)["year"] == 1980


def test_appendix_after_the_reference_list_is_indexed_but_the_list_is_not():
    from thesys.retrieval import chunks
    prose = "The invented intervention improved walking speed in the second group of participants. " * 12
    references = "\n".join(f"{n}. Author{n} A, Other B. Invented title {n}. J Inv. 20{10 + n:02d};{n}:1-9." for n in range(1, 30))
    pages = [{"number": 1, "text": prose, "review": False}, {"number": 2, "text": "References\n" + references, "review": False},
             {"number": 3, "text": references, "review": False},
             {"number": 4, "text": "Appendix A\n" + prose.replace("second", "third"), "review": False}]
    rows = list(chunks(pages))
    assert {row[0] for row in rows} == {1, 4}
    assert not any("Invented title" in row[-1] for row in rows)


def test_layout_refresh_without_metadata_flag_only_fills_empty_fields(tmp_path, monkeypatch):
    import json
    from thesys import db, reindex, worker
    monkeypatch.setattr(db, "DATA", tmp_path)
    db.initialize()
    with db.db() as conn:
        conn.execute("INSERT INTO projects (id, owner, name) VALUES ('p', 'teste', 'P')")
        conn.execute("""INSERT INTO documents (id, project, kind, format, name, sha, status, metadata)
                        VALUES ('d', 'p', 'article', 'pdf', 'a.pdf', 's', 'ready', ?)""",
                     (json.dumps({"title": "Stored title", "authors": "", "year": 1999}),))
    found = {"title": "New title", "authors": "Ana Beta", "year": 2021}
    monkeypatch.setattr(worker, "extract_pdf", lambda *_: {"pages": [], "metadata": found})
    for metadata, expected in ((False, ("Stored title", 1999)), (True, ("New title", 2021))):
        assert reindex.refresh_layout(metadata=metadata) == (1, 0)
        with db.db() as conn:
            stored = json.loads(conn.execute("SELECT metadata FROM documents").fetchone()[0])
        assert (stored["title"], stored["year"]) == expected and stored["authors"] == "Ana Beta"


def test_page_layout_survives_a_failed_table_detection(monkeypatch):
    import pymupdf
    from thesys.pdf import layout_features
    page = pymupdf.open().new_page()
    body = "The invented trial measured walking speed in two groups of invented participants over time. "
    for line in range(8):
        page.insert_text((72, 90 + 16 * line), body[:80])
    page.insert_text((72, 300), "Table 1. Invented results of the invented trial in both groups")
    monkeypatch.setattr(pymupdf.Page, "find_tables", lambda *_args, **_kwargs: None)
    features = layout_features(page, page.get_text("blocks"))
    assert features["tables"] == [] and features["captions"]


def test_shared_models_are_built_once():
    from thesys import retrieval
    assert hasattr(retrieval.embedding, "cache_clear") and hasattr(retrieval.reranker, "cache_clear")


def test_queries_are_translated_into_each_other_language_of_the_library(monkeypatch):
    from thesys import judgment
    asked = []
    monkeypatch.setattr(judgment, "translated_query", lambda run, claim, language: asked.append(language) or f"[{language}]")
    corpus = [{"id": key, "metadata": {"language": language}} for key, language in
              (("a", "en"), ("b", "es"), ("c", "pt"), ("d", "und"), ("e", None))]
    claim = {"claim": "O treino de força aumentou a velocidade de marcha dos participantes.", "quote": ""}
    run = {"corpus": corpus, "scope": {"language": "pt"}}
    assert judgment.queries(run, claim, "consulta", list("abcde")) == ["consulta", "[en]", "[es]"]
    assert asked == ["en", "es"]
    asked.clear()
    assert judgment.queries(run, claim, "consulta", ["c", "d"]) == ["consulta"] and asked == []

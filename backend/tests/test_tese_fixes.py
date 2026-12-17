"""Fixes measured on the Tese library (docs/analise-arquitetura-nota-10.md, 4.2.1 and 4.2.2). No network or LLM."""
from thesys import citations, retrieval, verification


def test_fusion_weights_are_equal_by_default(monkeypatch):
    monkeypatch.delenv("RAG_LEXICAL_WEIGHT", raising=False)
    monkeypatch.delenv("RAG_SEMANTIC_WEIGHT", raising=False)
    assert retrieval.fusion_weights(True) == (1., 1.) and retrieval.fusion_weights(False) == (1., 1.)
    monkeypatch.setenv("RAG_SEMANTIC_WEIGHT", "1.6")
    assert retrieval.fusion_weights(True) == (1., 1.6)


def test_numeric_conflict_read_as_contradiction_by_nli_is_contradiction():
    conflict = [{"thesis": "26 anos", "source": ["65 years"]}]
    checks = {"missing_numbers": ["26 anos"], "conflicts": conflict, "inference": {"entailment": .001, "contradiction": .98}}
    for verdict in ("sustentada", "parcial", "fora do escopo da fonte"):
        result, independent = verification.apply_checks({"verdict": verdict, "missing_information": []}, checks)
        assert result["verdict"] == "contraditória" and result["model_verdict"] == verdict and result["needs_review"]
        assert independent
    # Without the NLI reading the other way, a different value stays «parcial» as before.
    weak = {**checks, "inference": {"entailment": .3, "contradiction": .2}}
    result, _ = verification.apply_checks({"verdict": "sustentada", "missing_information": []}, weak)
    assert result["verdict"] == "parcial"


def test_file_label_reads_the_researchers_citation():
    assert citations.file_label("(Orientação) (Silva et al., 2018) Calf circumference.pdf") == {"authors": "Silva", "year": "2018"}
    assert citations.file_label("(Prevalência, Complemento) (Costa, Lima, Rocha, 2002) Low.pdf") == {
        "authors": "Costa; Lima; Rocha", "year": "2002"}
    assert citations.file_label("(Orientação) (Souza e Prado, 2014) Methods.pdf") == {"authors": "Souza; Prado", "year": "2014"}
    assert citations.file_label("(Park et al, 2013) An Elevation.pdf") == {"authors": "Park", "year": "2013"}
    assert citations.file_label("(Introdução) Sarcopenia review.pdf") is None
    assert citations.file_label(None) is None


def test_file_label_resolves_a_citation_the_pdf_metadata_misses():
    corpus = [{"id": "a", "name": "(Imuno) (Mendes et al., 2020) Triggering receptor.pdf",
               "metadata": {"authors": "Silva Filho; Ana Ramos", "year": 2020}},
              {"id": "b", "name": "(Teixeira et al., 2018) Sarcopenia.pdf", "metadata": {"authors": "", "year": 2009}}]
    assert citations.resolve_sources("(Mendes et al., 2020)", "", corpus) == (["a"], [])
    assert citations.resolve_sources("(TEIXEIRA et al., 2018)", "", corpus) == (["b"], [])


def test_copies_with_the_same_doi_are_one_work():
    corpus = [{"id": "en", "name": "Calf circumference.pdf",
               "metadata": {"title": "Calf circumference - clinical validation", "year": 2018, "doi": "10.1000/exemplo-2018"}},
              {"id": "pt", "name": "Circunferência da panturrilha.pdf",
               "metadata": {"title": "Circunferência da panturrilha - validação clínica", "year": 2018, "doi": "10.1000/exemplo-2018"}}]
    assert citations.same_work(["en", "pt"], corpus) == ["en"]
    corpus[1]["metadata"]["doi"] = "10.1/other"
    assert citations.same_work(["en", "pt"], corpus) == ["en", "pt"]


def test_abnt_two_author_citation_matches_the_metadata():
    meta = {"authors": "João Ferreira; Paula Nunes", "year": 2018}
    assert citations.matches_author("FERREIRA; NUNES, 2018", meta["authors"])
    assert citations.matches_author("Ferreira & Nunes, 2018", meta["authors"])
    assert not citations.matches_author("FERREIRA; SILVA, 2018", meta["authors"])
    corpus = [{"id": "g", "name": "Association.pdf", "metadata": meta}]
    assert citations.resolve_sources("(FERREIRA; NUNES, 2018)", "", corpus) == (["g"], [])

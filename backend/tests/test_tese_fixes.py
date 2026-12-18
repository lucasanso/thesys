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
    # Without the NLI reading the other way, a supported reading with a different value becomes «parcial»...
    weak = {**checks, "inference": {"entailment": .3, "contradiction": .2}}
    result, _ = verification.apply_checks({"verdict": "sustentada", "missing_information": []}, weak)
    assert result["verdict"] == "parcial"
    # ...but a reading that was already partial or out of scope is a contradiction: one wrong value is enough.
    for verdict in ("parcial", "fora do escopo da fonte"):
        result, _ = verification.apply_checks({"verdict": verdict, "missing_information": []}, weak)
        assert result["verdict"] == "contraditória" and result["model_verdict"] == verdict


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


def test_thesis_like_documents_are_secondary(monkeypatch):
    from thesys import sources
    article = "The prevalence of low muscle mass was 12% in men and 8% in women. " * 80
    thesis = ("A sarcopenia é uma doença que afeta a força e a massa muscular dos idosos, com uma perda que "
              "não é uniforme para os grupos (SILVA et al., 2020). ") * 40
    assert not sources.is_secondary("(Silva et al., 2018) Muscle.pdf", article)
    assert sources.is_secondary("Rascunho.pdf", thesis)
    assert sources.is_secondary("Tese de doutorado.pdf", article)
    sparse = ("A sarcopenia é uma doença que afeta a força e a massa muscular dos idosos, com uma perda que "
              "não é uniforme para os grupos. ") * 200 + "(SILVA, 2020)"
    assert not sources.is_secondary("Nota técnica.pdf", sparse)
    monkeypatch.setattr(sources, "secondary_document", lambda document, name="": document == "t")
    assert sources.primary_sources([{"id": "a"}, {"id": "t"}]) == ["a"]
    assert sources.primary_sources([{"id": "t"}]) == ["t"]


def test_numbers_without_unit_are_compared_by_their_statistic_and_alignment():
    from thesys.numbers import compare
    conflict = lambda claim, source: bool(compare(claim, source)[1])
    assert conflict("presença de sarcopenia (OR 0,58, IC95% 0,45−1,50)", "sarcopenia (OR 0.58, 95%CI 0.45−0.75)")
    assert conflict("razão de risco [HR] = 2,01, intervalo de confiança [IC] de 95% 0,41–3,92",
                    "hazard ratio [HR] = 2.01, 95% confidence interval [CI] 1.03–3.92")
    assert conflict("hazard ratios de 0,64 e 1,42, respectivamente", "with an HR of 1.61 and 1.42, respectively")
    assert conflict("valores de p menores que 0,03", "values of p<0.05")
    assert conflict("A partir dos dados de 34 estudos", "From the data in 68 studies")
    assert conflict("o percentil 40 inferior da força", "the lower 20th percentile of handgrip strength")
    assert conflict("associada em 55 dos 34 estudos e em oito das nove", "associated in 22 of 34 studies and in eight of nine")
    # Same values, or a passage that shares nothing with the claim, are not divergences.
    assert not conflict("OR 0,80 (IC95% 0,75−0,87)", "higher score (OR 0.80, 95%CI 0.75−0.87)")
    assert not conflict("prevalência de 64,8% (p = 0,02)", "deterioration was associated with mortality (HR 3.53)")
    assert not conflict("em 2019 foram 120 pacientes", "In 2019, 120 patients were enrolled")


def test_r50_finds_a_result_reported_with_two_values():
    from thesys import coherence
    abstract = {"location": "resumo", "text": "A prevalência de sarcopenia entre os 132 idosos avaliados foi de 23,5%. "
                                              "O estudo ocorreu em 2019."}
    results = {"location": "resultados", "text": "A prevalência de sarcopenia entre os 132 idosos avaliados foi de 32,5%, "
                                                 "maior que a esperada."}
    found = coherence.find([abstract, results])
    assert len(found) == 1 and found[0]["values"][0]["value"] == "23,5%"
    same_value = {"location": "resultados", "text": "A prevalência de sarcopenia entre os 132 idosos avaliados foi de 23,5%."}
    assert not coherence.find([abstract, same_value])
    groups = [{"location": "resultados", "text": "A prevalência de sarcopenia entre os 132 homens avaliados foi de 20,1%."},
              {"location": "discussão", "text": "A prevalência de sarcopenia entre as 132 mulheres avaliadas foi de 30,4%."}]
    assert not coherence.find(groups)


def test_r51_flags_an_abbreviation_never_defined_nor_in_the_library(monkeypatch):
    from thesys import terminology
    monkeypatch.setattr(terminology, "in_library", lambda project, abbreviation, documents: abbreviation == "SMI")
    parts = [{"location": 1, "text": "A Força de Preensão Manual (FPM) foi medida. O índice SMI e o escore QXZ "
                                     "foram calculados (SILVA et al., 2020). REVISÃO DE LITERATURA"},
             {"location": 2, "text": "A FPM caiu com a idade; o QXZ também."}]
    assert [item[0] for item in terminology.undefined(parts, "p")] == ["QXZ"]
    assert terminology.defined("ABVD – atividades básicas da vida diária", "ABVD")
    assert terminology.defined("O EWGSOP2 (European Working Group on Sarcopenia in Older People) revisou", "EWGSOP2")

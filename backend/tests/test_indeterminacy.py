from thesys.audit import (Quote, bibliography_entries, literal_evidence, locate, nearby_citation, reconcile,
                          resolve_sources, split_citation)


def test_grouped_and_narrative_citations_are_split():
    assert split_citation("(Silva, 2020; Souza et al., 2019)") == ["Silva, 2020", "Souza et al., 2019"]
    assert split_citation("Silva (2020)") == ["Silva, 2020"]
    assert split_citation("(Silva, 2020, 2021)") == ["Silva, 2020", "Silva, 2021"]
    assert split_citation("[1-3]") == ["[1-3]"]


def test_grouped_citation_resolves_each_source_and_multiline_bibliography():
    corpus = [{"id": "a", "metadata": {"authors": "Silva, J.", "year": 2020, "title": "Treino de força"}},
              {"id": "b", "metadata": {"authors": "Souza, M.; Lima, P.", "year": 2019}}]
    bibliography = "SILVA, J.\nTreino de força em idosos.\nRevista X, 2020.\nSOUZA, M.; LIMA, P. Outro estudo. 2019."
    assert len(bibliography_entries(bibliography)) == 2
    ids, pending = resolve_sources("(Silva, 2020; Souza et al., 2019; Costa, 2001)", bibliography, corpus)
    assert ids == ["a", "b"] and pending == [("Costa, 2001", "não localizada")]


def test_citation_without_bibliography_entry_uses_library_metadata():
    corpus = [{"id": "a", "metadata": {"authors": "Pereira, A.", "year": 2018}}]
    assert resolve_sources("(PEREIRA, 2018)", "", corpus) == (["a"], [])


def test_quotes_tolerate_pdf_extraction_differences():
    text = "O treino aumentou a for-\nça muscular em 12 %  dos  participantes “idosos”."
    start, end = locate('aumentou a força muscular em 12 % dos participantes "idosos"', text)
    assert text[start:end].startswith("aumentou") and text[start:end].endswith("idosos")
    row = {"id": "c1", "text": text, "start": 100, "document": "d", "name": "n", "page": 1, "printed": "1",
           "section": "s", "review": 0}
    found = literal_evidence([Quote(chunk_id="c1", quote="aumentou a forca muscular"),
                              Quote(chunk_id="c1", quote="frase inventada que não existe")], [row])
    assert len(found) == 1 and found[0]["start"] == 109


def test_citation_at_end_of_paragraph_is_attached_to_claim():
    text = "O treino aumentou a força. Também reduziu quedas em idosos (Silva, 2020).\n\nOutro parágrafo."
    assert nearby_citation(text, 0, 26) == "(Silva, 2020)"
    assert nearby_citation("Segundo Silva et al. (2020), o treino funciona.", 29, 47) == "Silva et al. (2020)"


def test_reconcile_keeps_consistent_evidence():
    supported = {"verdict": "sustentada", "needs_review": False}
    unknown = {"verdict": "indeterminada", "needs_review": True}
    assert reconcile(unknown, supported) == supported
    assert reconcile({"verdict": "parcial", "needs_review": True}, unknown)["verdict"] == "parcial"
    assert reconcile({"verdict": "parcial"}, {"verdict": "não sustentada"})["disagreement"]

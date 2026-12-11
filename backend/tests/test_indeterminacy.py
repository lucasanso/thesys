from thesys.citations import bibliography_entries, nearby_citation, resolve_sources, split_citation
from thesys.evidence import Quote, literal_evidence
from thesys.judgment import reconcile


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
    assert ids == ["a", "b"] and pending == [("Costa, 2001", "não localizada", [])]


def test_citation_without_bibliography_entry_uses_library_metadata():
    corpus = [{"id": "a", "metadata": {"authors": "Pereira, A.", "year": 2018}}]
    assert resolve_sources("(PEREIRA, 2018)", "", corpus) == (["a"], [])


def test_unverifiable_quote_does_not_discard_valid_evidence():
    text = "O treino aumentou a força muscular em 12% dos participantes idosos."
    row = {"id": "c1", "text": text, "start": 100, "document": "d", "name": "n", "page": 1, "printed": "1",
           "section": "s", "review": 0}
    found = literal_evidence([Quote(chunk_id="c1", quote="aumentou a força muscular em 12%"),
                              Quote(chunk_id="c1", quote="frase inventada que não existe na fonte")], [row])
    assert len(found) == 1 and found[0]["start"] == 109
    assert literal_evidence([Quote(chunk_id="c1", quote="frase inventada que não existe na fonte")], [row]) is None


def test_citation_at_end_of_paragraph_is_attached_to_claim():
    text = "O treino aumentou a força. Também reduziu quedas em idosos (Silva, 2020).\n\nOutro parágrafo."
    assert nearby_citation(text, 0, 26) == "Silva, 2020"
    assert nearby_citation("O treino funciona. Segundo Silva et al. (2020), isso vale.", 0, 18).endswith("Silva et al. (2020)")


def test_reconcile_keeps_consistent_evidence():
    supported = {"verdict": "sustentada", "needs_review": False}
    unknown = {"verdict": "indeterminada", "needs_review": True}
    assert reconcile(unknown, supported) == supported
    assert reconcile({"verdict": "parcial", "needs_review": True}, unknown)["verdict"] == "parcial"
    assert reconcile({"verdict": "parcial"}, {"verdict": "não sustentada"})["disagreement"]


# --- Classes, decomposition, extraction and reason codes -------------------------------------------------

import pytest

from thesys import judgment
from thesys.audit import metrics
from thesys.judgment import combine
from thesys.pdf import garbled
from thesys.segmentation import excerpt_spans


def test_compound_claim_verdict_is_derived_from_its_parts():
    assert combine(["sustentada"]) is None
    assert combine(["sustentada", "sustentada"]) == "sustentada"
    assert combine(["sustentada", "não sustentada"]) == "parcial"
    assert combine(["parcial", "contraditória"]) == "contraditória"
    assert combine(["não sustentada", "indeterminada"]) == "não sustentada"
    assert combine(["fora do escopo da fonte", "indeterminada"]) == "fora do escopo da fonte"


def test_sentences_are_not_split_at_abbreviations():
    text = "Segundo Silva et al. (2020), o treino reduziu quedas. Ver Fig. 2 e p. 34. Conforme J. Silva, funciona."
    assert [text[a:b] for a, b in excerpt_spans(text).values()] == [
        "Segundo Silva et al. (2020), o treino reduziu quedas.", "Ver Fig. 2 e p. 34.", "Conforme J. Silva, funciona."]


def test_broken_text_layer_is_detected():
    assert garbled(" " * 100)
    assert not garbled("Um texto comum extraído corretamente do artigo científico. " * 10)


def test_indeterminate_reasons_are_counted():
    report = metrics([{"verdict": "indeterminada", "reason_code": "referencia_ambigua"},
                      {"verdict": "indeterminada", "reason_code": "referencia_ambigua"},
                      {"verdict": "indeterminada"}, {"verdict": "sem referência"}, {"verdict": "sustentada"}])
    assert report["verified"] == 1 and report["counts"]["sem referência"] == 1
    assert [(item["code"], item["count"]) for item in report["indeterminate_reasons"]] == [
        ("referencia_ambigua", 2), ("outro", 1)]


@pytest.fixture
def run(monkeypatch):
    rows = {"a": {"id": "ca", "document": "a", "name": "A", "page": 1, "text": "Trecho do artigo A."},
            "b": {"id": "cb", "document": "b", "name": "B", "page": 1, "text": "Trecho do artigo B."}}
    monkeypatch.setattr(judgment, "retrieve", lambda project, query, ids, *args, **kwargs: [
        rows[item] for item in ids if item in rows])
    monkeypatch.setattr(judgment, "fit", lambda found, **kwargs: found)
    return {"project": "p", "bibliography": "", "scope": {}, "corpus": [
        {"id": "a", "metadata": {"authors": "Silva", "year": 2020, "title": "Estudo A"}},
        {"id": "b", "metadata": {"authors": "Silva", "year": 2020, "title": "Estudo B"}}]}


def answer(verdict, document="a"):
    return {"verdict": verdict, "issue_types": [], "rationale": "r", "recommendation": "", "needs_review": False,
            "missing_information": [], "parts": [],
            "evidence": [{"document": document, "quote": "Trecho do artigo.", "review_required": False}]}


CLAIM = {"claim": "O treino reduz quedas.", "quote": "O treino reduz quedas (Silva, 2020).",
         "citation": "(Silva, 2020)", "location": {"page": 1}, "extraction_review": False}


def test_uncited_claim_gets_its_own_class(run):
    result = judgment.audit_claim(run, {**CLAIM, "citation": ""})
    assert result["verdict"] == "sem referência" and result["complementary"]


def test_ambiguous_reference_is_resolved_by_content(run, monkeypatch):
    monkeypatch.setattr(judgment, "judge", lambda run, claim, rows, expanded: (
        answer("sustentada") if rows[0]["document"] == "a" else answer("fora do escopo da fonte", "b"), None))
    result = judgment.audit_claim(run, CLAIM)
    assert result["verdict"] == "sustentada" and result["citation_status"] == "desambiguada" and result["needs_review"]


def test_conflicting_candidates_stay_ambiguous(run, monkeypatch):
    monkeypatch.setattr(judgment, "judge", lambda run, claim, rows, expanded: (
        answer("sustentada") if rows[0]["document"] == "a" else answer("contraditória", "b"), None))
    result = judgment.audit_claim(run, CLAIM)
    assert result["verdict"] == "indeterminada" and result["reason_code"] == "referencia_ambigua"
    assert "Estudo A" in result["rationale"]


def test_extraction_flags_no_longer_discard_the_judgment(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    flagged = {**answer("sustentada"), "evidence": [{"document": "a", "quote": "Trecho.", "review_required": True}]}
    monkeypatch.setattr(judgment, "judge", lambda *args: (flagged, None))
    result = judgment.audit_claim(run, {**CLAIM, "extraction_review": True})
    assert result["verdict"] == "sustentada" and result["needs_review"]
    assert any("revisão de extração" in item for item in result["missing_information"])


def test_outside_scope_is_a_verdict_and_failures_have_codes(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    monkeypatch.setattr(judgment, "judge", lambda *args: (answer("fora do escopo da fonte"), None))
    assert judgment.audit_claim(run, CLAIM)["verdict"] == "fora do escopo da fonte"
    monkeypatch.setattr(judgment, "judge", lambda *args: (None, "sem evidência"))
    assert judgment.audit_claim(run, CLAIM)["reason_code"] == "avaliacao_invalida"

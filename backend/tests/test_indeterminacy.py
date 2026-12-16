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
    # A citation inside the next sentence belongs to that sentence, not to the claim before it.
    assert nearby_citation("O treino funciona. Segundo Silva et al. (2020), isso vale.", 0, 18) == ""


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
    monkeypatch.setattr(judgment, "document_chunks", lambda project, ids: [])
    return {"project": "p", "bibliography": "", "scope": {}, "corpus": [
        {"id": "a", "metadata": {"authors": "Silva", "year": 2020, "title": "Estudo A"}},
        {"id": "b", "metadata": {"authors": "Silva", "year": 2020, "title": "Estudo B"}}]}


def answer(verdict, document="a"):
    return {"verdict": verdict, "issue_types": [], "rationale": "r", "recommendation": "", "needs_review": False,
            "missing_information": [], "parts": [],
            "evidence": [{"document": document, "quote": "Trecho do artigo.", "review_required": False}]}


CLAIM = {"claim": "O treino reduz quedas.", "quote": "O treino reduz quedas (Silva, 2020).",
         "citation": "(Silva, 2020)", "location": {"page": 1}, "extraction_review": False}


def test_uncited_claim_without_library_support_gets_its_own_class(run, monkeypatch):
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (None, "sem evidência"))
    result = judgment.audit_claim(run, {**CLAIM, "citation": ""})
    assert result["verdict"] == "sem atribuição" and result["complementary"]


def test_uncited_claim_is_classified_against_the_library(run, monkeypatch):
    monkeypatch.setattr(judgment, "score_candidates", lambda *_: ("a", {}))
    monkeypatch.setattr(judgment, "compare_batch", lambda *args, **kwargs: {
        **answer("sustentada"), "scope_match": "direto",
    })
    result = judgment.audit_claim(run, {**CLAIM, "citation": ""})
    assert result["verdict"] == "sustentada" and result["citation_origin"] == "inferida_rag"
    assert result["needs_review"] and "Considere citar Estudo A" in result["recommendation"]
    report = metrics([result, {"verdict": "sustentada"}])
    assert report["iff"] == 100 and report["verified"] == 1 and report["uncited_evaluated"] == 1
    assert report["iff_by_origin"]["inferida_rag"] == 100 and report["integrity"] == 50


def test_ambiguous_reference_is_resolved_by_content(run, monkeypatch):
    monkeypatch.setattr(judgment, "judge", lambda run, claim, rows, expanded, **kwargs: (
        answer("sustentada") if rows[0]["document"] == "a" else answer("fora do escopo da fonte", "b"), None))
    result = judgment.audit_claim(run, CLAIM)
    assert result["verdict"] == "sustentada" and result["citation_status"] == "desambiguada" and result["needs_review"]


def test_conflicting_candidates_stay_ambiguous(run, monkeypatch):
    monkeypatch.setattr(judgment, "judge", lambda run, claim, rows, expanded, **kwargs: (
        answer("sustentada") if rows[0]["document"] == "a" else answer("contraditória", "b"), None))
    result = judgment.audit_claim(run, CLAIM)
    assert result["verdict"] == "indeterminada" and result["reason_code"] == "referencia_ambigua"
    assert "Estudo A" in result["rationale"]


def test_extraction_flags_no_longer_discard_the_judgment(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    flagged = {**answer("sustentada"), "evidence": [{"document": "a", "quote": "Trecho.", "review_required": True}]}
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (flagged, None))
    result = judgment.audit_claim(run, {**CLAIM, "extraction_review": True})
    assert result["verdict"] == "sustentada" and result["needs_review"]
    assert any("revisão de extração" in item for item in result["missing_information"])


def test_outside_scope_is_a_verdict_and_failures_have_codes(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (answer("fora do escopo da fonte"), None))
    assert judgment.audit_claim(run, CLAIM)["verdict"] == "fora do escopo da fonte"
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (None, "sem evidência"))
    assert judgment.audit_claim(run, CLAIM)["reason_code"] == "avaliacao_invalida"


# --- Citation benchmark, integrity index, tiebreak and whole-source reading ------------------------------

import json
from pathlib import Path

from thesys.citation_benchmark import evaluate as citation_benchmark
from thesys.citations import link_citation


def test_citation_benchmark_thresholds():
    result = citation_benchmark(json.loads((Path(__file__).parent / "fixtures" / "citation_benchmark.json").read_text()))
    assert result["resolution_cases"] >= 90
    assert result["resolution_accuracy"] >= .97, result["failures"]
    assert result["wrong_link_rate"] == 0, result["failures"]
    assert result["segmentation_accuracy"] == 1, result["failures"]


def test_paragraph_citation_is_marked():
    text = "O treino aumentou a força. Também reduziu quedas (Silva, 2020).\n\nNovo."
    assert link_citation(text, 0, 26) == ("Silva, 2020", "fim do parágrafo")
    assert link_citation("Reduziu quedas (SILVA; COSTA, 2020) em idosos.", 0, 14) == ("SILVA; COSTA, 2020", "mesma frase")


def test_integrity_counts_uncited_and_out_of_scope_claims():
    report = metrics([{"verdict": "sustentada"}, {"verdict": "sem referência"}, {"verdict": "fora do escopo da fonte"},
                      {"verdict": "indeterminada"}])
    assert report["iff"] == 100 and round(report["integrity"], 1) == 33.3 and report["assessed"] == 3


def test_third_reading_settles_a_critical_split(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    readings = iter([answer("contraditória"), answer("não sustentada"), answer("não sustentada")])
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (next(readings), None))
    result = judgment.audit_claim(run, CLAIM)
    assert result["verdict"] == "não sustentada" and result["needs_review"] and result["tiebreak"]
    readings = iter([answer("contraditória"), answer("não sustentada"), answer("parcial")])
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (next(readings), None))
    assert judgment.audit_claim(run, CLAIM)["reason_code"] == "divergencia_critica"


def test_short_source_is_read_whole(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    chunks = [{"id": f"c{i}", "document": "a", "name": "A", "page": i, "text": f"Parte {i} do artigo."} for i in range(4)]
    monkeypatch.setattr(judgment, "document_chunks", lambda project, ids: chunks)
    monkeypatch.setattr(judgment, "retrieve", lambda *args, **kwargs: pytest.fail("a busca não deveria ser usada"))
    seen = []
    monkeypatch.setattr(judgment, "judge", lambda run, claim, rows, expanded, **kwargs: (
        seen.append((rows, kwargs)) or answer("sustentada"), None))
    monkeypatch.setattr(judgment, "estimate_confidence", lambda *args, **kwargs: {})
    judgment.evaluate(run, CLAIM, "q", ["a"])
    assert seen[0][0] == chunks and seen[0][1]["whole"]


def test_neighbors_follow_the_first_hits():
    chunks = [{"id": f"c{i}", "document": "a"} for i in range(5)]
    assert [row["id"] for row in judgment.with_neighbors([chunks[2], chunks[4]], chunks, 1)] == ["c1", "c2", "c3", "c4"]


def test_english_sources_get_a_translated_query(run, monkeypatch):
    run["corpus"] = [{"id": "a", "metadata": {"language": "en"}}]
    monkeypatch.setattr(judgment, "english_query", lambda run, claim: "training reduces falls")
    claim = {**CLAIM, "claim": "O treino reduz quedas em idosos que vivem na comunidade.", "quote": "O treino reduz quedas em idosos que vivem na comunidade."}
    assert judgment.queries(run, claim, "q", ["a"]) == ["q", "training reduces falls"]


# --- Numbers, researcher examples and local inference ----------------------------------------------------

from thesys import nli
from thesys.numbers import compare as compare_numbers


def test_numbers_are_compared_across_notations():
    assert compare_numbers("A queda caiu 12% (SILVA, 2020).", "Falls fell by 12 % overall.", citation="(SILVA, 2020)") == ([], [])
    assert compare_numbers("Prevalência de 0,12.", "prevalence of 12 percent") == ([], [])
    assert compare_numbers("Foram 1.200 pacientes.", "1,200 patients were included") == ([], [])
    assert compare_numbers("Dose de 3,5 mg/kg.", "a dose of 3.5 mg/kg") == ([], [])
    assert compare_numbers("A queda caiu 12%.", "Falls fell by 21%.") == (["12%"], [{"thesis": "12%", "source": ["21%"]}])


def test_researcher_corrections_become_examples():
    def row(predicted, reviewed, note=""):
        return (json.dumps({"claim": f"afirmação {predicted}->{reviewed}", "verdict": predicted,
                            "evidence": [{"quote": "Trecho da fonte."}]}),
                json.dumps({"verdict": reviewed, "note": note}))
    rows = [row("sustentada", "parcial", "A fonte trata só de homens."), row("parcial", "parcial"),
            row("indeterminada", "sustentada"), row("sustentada", "sustentada")]
    examples = judgment.select_examples(rows, 3)
    assert [item["verdict"] for item in examples] == ["parcial", "sustentada", "parcial"]
    assert examples[0]["researcher_note"] == "A fonte trata só de homens."


def test_numeric_conflict_downgrades_support(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    supported = {**answer("sustentada"), "evidence": [{"document": "a", "quote": "Falls fell by 21% overall.",
                                                       "review_required": False}]}
    monkeypatch.setattr(judgment, "judge", lambda *args, **kwargs: (supported, None))
    result = judgment.audit_claim(run, {**CLAIM, "quote": "O treino reduz quedas em 12% (Silva, 2020)."})
    assert result["verdict"] == "parcial" and result["numeric_conflicts"] and result["needs_review"]


def test_inference_hints_reach_the_judge_and_check_the_evidence(run, monkeypatch):
    run["corpus"] = run["corpus"][:1]
    monkeypatch.setenv("NLI_MODEL", "modelo-local")
    # Entailment for the hint sentence; contradiction for the evidence check.
    monkeypatch.setattr(nli, "classify", lambda pairs: [(0.95, 0.04, 0.01) if "reduziu" in premise else (0.01, 0.02, 0.97)
                                                         for premise, _ in pairs])
    monkeypatch.setattr(judgment, "researcher_examples", lambda project: [])
    monkeypatch.setattr(judgment, "cached_response", lambda *args, **kwargs: ("key", None))
    monkeypatch.setattr(judgment, "save_response", lambda *args, **kwargs: None)
    rows = [{"id": "ca", "document": "a", "name": "A", "page": 1, "printed": "1", "section": "s", "start": 0,
             "review": 0, "text": "O programa de treino reduziu quedas em idosos da comunidade."}]
    sent = {}

    def fake_call(project, run_id, step, instruction, payload, schema, **kwargs):
        sent.update(payload=payload, instruction=instruction)
        return {**answer("sustentada"), "evidence": [{"chunk_id": "1", "quote": rows[0]["text"]}]}

    monkeypatch.setattr(judgment, "call", fake_call)
    result, _ = judgment.judge({**run, "id": "r", "prompt": "p"}, CLAIM, rows, False)
    assert sent["payload"]["cited_evidence"][0]["inference_hint"]["entails"]["probability"] == .95
    assert "inference_hint" in sent["instruction"] and result["verdict"] == "sustentada"
    assert nli.evidence_agreement("x", ["trecho contrário"]) == (0.01, 0.97)


def test_reranker_scores_are_cached_and_only_the_head_is_reranked(monkeypatch):
    from thesys import retrieval
    scored = []

    class Fake:
        def rerank(self, query, texts, batch_size):
            scored.extend(texts)
            return (float(len(text)) for text in texts)

    monkeypatch.setattr(retrieval, "reranker", lambda: Fake())
    monkeypatch.setattr(retrieval, "_SCORES", retrieval.OrderedDict())
    rows = [{"text": "x" * (index + 1)} for index in range(15)]
    assert retrieval.rerank_scores("q", rows[:12]) == [float(index + 1) for index in range(12)]
    retrieval.rerank_scores("q", rows)
    assert len(scored) == 15 and retrieval.take_stats()["rerank"]["n"] == 15


def test_possible_hallucination_signals():
    from thesys.risk import assess
    bibliography = "SILVA, J. Estudo do sono. Revista, 2020."
    assert assess({"verdict": "sustentada", "citation": "(SILVA, 2020)"}, bibliography) == (None, [])
    level, signals = assess({"verdict": "fonte não disponível", "citation": "(COSTA, 2019)"}, bibliography)
    assert level == "alta" and signals == ["referencia_inexistente"]
    assert assess({"verdict": "não sustentada", "citation": "(SILVA, 2020)"}, bibliography) == ("moderada", ["sem_lastro"])
    assert assess({"verdict": "contraditória", "citation_status": "sem citação", "citation": ""}) == (None, [])
    assert assess({"verdict": "sem referência", "citation_status": "sem citação", "citation": ""}) == (None, [])


def test_metrics_count_hallucination_risk():
    from thesys.audit import metrics
    rows = [{"verdict": "sustentada", "hallucination_risk": None},
            {"verdict": "contraditória", "hallucination_risk": "alta"}]
    assert metrics(rows)["hallucination_risk"] == {"alta": 1, "moderada": 0}


def test_uncited_judge_is_told_the_sources_are_the_closest_articles(run, monkeypatch):
    prompts = []

    def call(project, run_id, step, instruction, *args, **kwargs):
        prompts.append(instruction)
        raise StopIteration

    monkeypatch.setattr(judgment, "call", call)
    monkeypatch.setattr(judgment, "cached_response", lambda *args: ("k", None))
    monkeypatch.setattr(judgment, "researcher_examples", lambda project: [])
    run = {**run, "id": "r", "prompt": "p"}
    claim = {"claim_id": "c", "claim": "A", "quote": "A", "citation": "", "citation_status": "sem citação",
             "location": {"page": 1}, "extraction_review": False}
    with pytest.raises(StopIteration):
        judgment.judge(run, claim, [{"id": "k", "document": "d", "name": "D", "page": 1, "section": "", "text": "t",
                                     "review": False}], False)
    assert prompts and "não tem citação" in prompts[0]


def test_references_line_in_table_of_contents_does_not_stop_indexing():
    from thesys.retrieval import chunks
    body = "Resultados do estudo com adultos. " * 60
    pages = [{"number": 1, "text": "Sumário\nIntrodução\nReferências\n"},
             *[{"number": n, "text": body} for n in range(2, 7)],
             {"number": 7, "text": body + "\nReferências\nSILVA, J. Estudo. 2020."}]
    indexed = {row[0] for row in chunks(pages)}
    assert indexed == set(range(1, 8))
    assert not any("SILVA, J." in row[-1] for row in chunks(pages))

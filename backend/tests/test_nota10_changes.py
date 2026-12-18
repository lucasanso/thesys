"""Regression tests for the nota-10 plan (analise-arquitetura-nota-10.md): one per change, no network or LLM."""
import json
import os

from thesys import citations, decisor, filelock, llm, open_metadata, verification


def test_o01_numeric_conflict_turns_sustentada_into_parcial():
    checks = {"missing_numbers": ["30%"], "conflicts": [{"thesis": "30%", "source": ["7%"]}], "inference": None}
    result, independent = verification.apply_checks({"verdict": "sustentada", "missing_information": []}, checks)
    assert result["verdict"] == "parcial" and result["needs_review"] and not independent


def test_o01_nli_confirms_contradiction():
    checks = {"missing_numbers": [], "conflicts": [], "inference": {"entailment": .01, "contradiction": .97}}
    result, independent = verification.apply_checks({"verdict": "contraditória", "missing_information": []}, checks)
    assert independent and result["inference"]["contradiction"] == .97


def test_o01_settles_indeterminate_only_with_cited_evidence():
    evidence = [{"document": "a", "quote": "x"}]
    contradiction = {"missing_numbers": [], "conflicts": [], "inference": {"entailment": .02, "contradiction": .95}}
    assert verification.settle_indeterminate(evidence, ["contraditória", "indeterminada"], contradiction, ["a"]) == "contraditória"
    assert verification.settle_indeterminate(evidence, ["contraditória"], contradiction, ["b"]) is None
    assert verification.settle_indeterminate([], ["contraditória"], contradiction, ["a"]) is None
    support = {"missing_numbers": [], "conflicts": [], "inference": {"entailment": .96, "contradiction": .01}}
    assert verification.settle_indeterminate(evidence, ["sustentada"], support, ["a"]) == "sustentada"
    assert verification.settle_indeterminate(evidence, [], support, ["a"]) is None  # NLI alone never supports
    conflict = {"missing_numbers": ["12%"], "conflicts": [{"thesis": "12%", "source": ["21%"]}],
                "inference": {"entailment": .3, "contradiction": .6}}
    assert verification.settle_indeterminate(evidence, ["sustentada"], conflict, ["a"]) == "contraditória"


def test_o07_sampling_is_fixed_and_can_be_turned_off(monkeypatch):
    monkeypatch.delenv("LLM_TEMPERATURE", raising=False)
    monkeypatch.delenv("LLM_SEED", raising=False)
    assert llm.sampling_options() == {"temperature": 0.0, "seed": 20261217}
    monkeypatch.setenv("LLM_TEMPERATURE", "")
    monkeypatch.setenv("LLM_SEED", "")
    assert llm.sampling_options() == {}


def test_o06_first_reading_uses_cheap_model(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "strong-model")
    monkeypatch.setenv("LLM_FIRST_READING_MODEL", "cheap-model")
    assert llm.settings("deep_analysis_first")[0] == "cheap-model"
    assert llm.settings("deep_analysis")[0] == "strong-model"


def test_a09_file_lock_is_exclusive(tmp_path):
    path = tmp_path / "x.lock"
    with path.open("a") as first, path.open("a") as second:
        filelock.lock(first, blocking=False)
        try:
            filelock.lock(second, blocking=False)
        except BlockingIOError:
            pass
        else:
            raise AssertionError("o segundo bloqueio deveria falhar")


def test_r20_year_one_off_only_when_unique():
    corpus = [{"id": "a", "metadata": {"authors": "Silva Filho, J.", "year": 2019}}]
    assert citations.metadata_match("(SILVA FILHO, 2020)", corpus) == ["a"]
    corpus.append({"id": "b", "metadata": {"authors": "Silva Filho, J.", "year": 2021}})
    assert citations.metadata_match("(SILVA FILHO, 2020)", corpus) == []
    assert citations.metadata_match("(SILVA FILHO, 2019)", corpus) == ["a"]


def test_r10_open_metadata_fills_missing_never_edited(monkeypatch):
    monkeypatch.setenv("OPEN_METADATA", "1")
    monkeypatch.setattr(open_metadata, "fetch", lambda doi=None, title=None: (
        {"title": "T", "authors": "Ana Souza", "year": 2021, "doi": "10.1/x"}, "openalex"))
    result = open_metadata.complete({"title": "Mine", "authors": "", "year": None, "doi": "10.1/x", "edited": ["year"]})
    assert result["title"] == "Mine" and result["authors"] == "Ana Souza" and result["year"] is None
    assert result["field_origin"] == {"title": "pdf", "doi": "pdf", "authors": "openalex"}
    monkeypatch.setenv("OPEN_METADATA", "0")
    assert "field_origin" not in open_metadata.complete({"title": "", "authors": ""})


def test_o02_decisor_is_off_without_model_and_learns(monkeypatch, tmp_path):
    monkeypatch.delenv("DECISOR_MODEL", raising=False)
    decisor.model.cache_clear()
    assert decisor.calibrated({"verdict": "sustentada"}) is None
    good = {"verdict": "sustentada", "inference": {"entailment": .97, "contradiction": 0}}
    bad = {"verdict": "sustentada", "inference": {"entailment": .05, "contradiction": .9}}
    weights = decisor.train([decisor.features(good)] * 20 + [decisor.features(bad)] * 20, [1.] * 20 + [0.] * 20,
                            epochs=400)
    path = tmp_path / "d.json"
    path.write_text(json.dumps({"weights": weights}))
    monkeypatch.setenv("DECISOR_MODEL", str(path))
    decisor.model.cache_clear()
    assert decisor.calibrated(good) is None  # a model trained on other features is ignored
    path.write_text(json.dumps({"version": decisor.VERSION, "weights": weights}))
    decisor.model.cache_clear()
    assert decisor.calibrated(good) > 80 > 20 > decisor.calibrated(bad)
    decisor.model.cache_clear()


def test_o05_anaphora_detection():
    from thesys.extraction import ANAPHORA
    assert ANAPHORA.search("Esse efeito foi maior em mulheres.")
    assert ANAPHORA.search("Os autores relataram 12% de queda.")
    assert not ANAPHORA.search("A força de preensão caiu 12% em idosos.")


def test_o06_cheap_first_reading_keeps_the_deep_schema(monkeypatch):
    from thesys import comparison
    seen = {}

    def call(project, run, name, instruction, payload, schema, **kwargs):
        seen["name"], seen["schema"] = name, schema
        raise comparison.ContextFailure("stop")

    monkeypatch.setattr(comparison, "call", call, raising=False)
    monkeypatch.setattr(comparison, "cached_response", lambda *args, **kwargs: ("k", None))
    try:
        comparison.compare_batch({"project": "p", "id": "r", "prompt": "v"}, "x", [{"id": "1", "document": "a", "text": "t", "name": "n",
                                                                   "page": 1, "start": 0, "end": 1}],
                                 purpose="deep_analysis_first")
    except Exception as error:
        seen.setdefault("error", repr(error))
    assert seen.get("name") == "deep_analysis_first", seen
    assert "scope" in str(seen.get("schema")), "a primeira leitura barata precisa do esquema com escopo"


def test_r20_undated_work_matches_by_unique_author():
    corpus = [{"id": "a", "metadata": {"authors": "Ana Kamwa; B. Jackson", "year": None}},
              {"id": "b", "metadata": {"authors": "Carla Souza", "year": None}}]
    assert citations.metadata_match("(Kamwa et al., 2023)", corpus) == ["a"]
    corpus.append({"id": "c", "metadata": {"authors": "Ana Kamwa", "year": None}})
    assert citations.metadata_match("(Kamwa et al., 2023)", corpus) == []


def test_registry_authors_fix_misread_first_author():
    corpus = [{"id": "gold", "metadata": {"authors": "Solange Dellaroza; Susanne Betiolli", "year": None,
                                          "registry": {"authors": "Jorge Sousa; Solange Dellaroza", "year": 2018}}},
              {"id": "other", "metadata": {"authors": "Hermínia Sichinels; Antonio Carlos Sobral Sousa", "year": 2018}}]
    assert citations.metadata_match("(SOUSA et al., 2018)", corpus) == ["gold"]


def test_fuzzy_title_needs_long_close_titles():
    assert open_metadata.same_title("Frailty prevalence and aging in Lianyungang: a cross-sectional study",
                                    "Frailty prevalence and aging in Lianyungang")
    assert not open_metadata.same_title("Frailty", "Frailty in older adults")


def test_hyphenated_names_are_whole_words():
    corpus = [{"id": "coauthor", "metadata": {"authors": "Li Meng; Pu-lin Yu", "year": 2022}},
              {"id": "gold", "metadata": {"authors": "Hongxiao Lin; Dongyan Wang", "year": 2023}}]
    assert citations.metadata_match("(Lin et al., 2022)", corpus) == ["gold"]
    corpus = [{"id": "compound", "metadata": {"authors": "Miguel Pérez-Belmonte; R. Gómez", "year": 2022}},
              {"id": "gold", "metadata": {"authors": "Kevin Perez; Serban Ciotlos", "year": 2022}}]
    assert citations.metadata_match("(PEREZ et al., 2022)", corpus) == ["gold"]
    assert citations.metadata_match("(PÉREZ-BELMONTE et al., 2022)", corpus) == ["compound"]


def test_ingest_prefetch_hands_over_finished_extraction(monkeypatch):
    from thesys import worker
    calls = []
    monkeypatch.setattr(worker, "extract_pdf", lambda source, checkpoint: calls.append(source) or {"pages": [source]})
    monkeypatch.setattr(worker, "original", lambda project, document, kind: f"{project}/{document}.{kind}")

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, *args):
            class Rows:
                def fetchall(self):
                    return [{"id": "d2", "project": "p", "format": "pdf", "sha": "s2"}]
            return Rows()

    monkeypatch.setattr(worker, "db", lambda: Conn())
    ahead = worker.Prefetch(2)
    ahead.refill()
    assert ahead.take("d2", "other-hash") is None  # a changed file is extracted again
    ahead.refill()
    assert ahead.take("d2", "s2") == {"pages": ["p/d2.pdf"]}
    assert ahead.take("d2", "s2") is None


def test_passage_hygiene_keeps_original_positions():
    from thesys import retrieval
    header = "Clinical Nursing Studies 2019, Vol. 7, No. 1"
    body = ("The prevalence of sarcopenia based on low muscle mass among the males and females was 66% and 73%, "
            "respec-\ntively. The overwhelming majority had class I sarcopenia, specifically 59% of the males and "
            "most of the females in the long term care sample.")
    pages = [{"number": n, "text": f"{header}\n\n{body}\n\nHunt et al.\nPage {n}", "review": False} for n in range(1, 5)]
    rows = list(retrieval.chunks(pages))
    assert rows and all(header not in text and "Page" not in text for *_, text in rows)
    for number, _, start, end, text in rows:
        assert pages[number - 1]["text"][start:end] == text  # exact ranges for PDF highlighting
    assert "respectively" in retrieval.readable(rows[0][-1]) and "\n" not in retrieval.readable(rows[0][-1])


def test_cover_page_and_scraps_are_not_indexed():
    from thesys import retrieval
    cover = {"number": 1, "text": "See discussions, stats, and author profiles for this publication\nCITATIONS 12 READS 165\n5 authors, including:", "review": False}
    scrap = {"number": 2, "text": "28.4 (67)\n2", "review": False}
    assert list(retrieval.chunks([cover, scrap])) == []

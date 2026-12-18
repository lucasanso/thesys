"""Findings extended beyond the source and sentences pasted from a PDF."""
import pytest

from thesys import extension

ROW = {"id": "c1", "document": "d1", "name": "a.pdf", "page": 1, "printed": None, "section": "", "start": 0, "end": 90,
       "review": False, "format": "pdf",
       "text": "In women aged 18 to 34 in Kenya, reproductive coercion was associated with unintended pregnancy."}
RUN = {"project": "p", "id": "r"}
ANSWER = {"extension": "mulheres de todos os países", "finding": "Em mulheres de 18 a 34 anos no Quênia, a coerção "
          "reprodutiva associou-se à gravidez não pretendida.", "relation": "estende", "chunk_id": "1", "quote": ROW["text"]}


def ask(monkeypatch, answer, scores=(.9, .1, .0)):
    monkeypatch.setattr(extension, "cached_response", lambda *a, **k: ("k", None))
    monkeypatch.setattr(extension, "save_response", lambda *a, **k: None)
    monkeypatch.setattr(extension, "call", lambda *a, **k: answer)
    monkeypatch.setattr(extension.nli, "enabled", lambda: True)
    monkeypatch.setattr(extension.nli, "classify", lambda pairs: [scores for _ in pairs])
    return extension.extended_finding(RUN, {"quote": "A relação valeria para mulheres de todos os países."}, [ROW])


def test_extended_finding_is_partial_and_names_both_parts(monkeypatch):
    result = ask(monkeypatch, ANSWER)
    assert result["verdict"] == "parcial" and result["evidence"][0]["document"] == "d1"
    assert "Quênia" in result["rationale"] and "todos os países" in result["rationale"]


@pytest.mark.parametrize("change", [{"extension": ""}, {"relation": "contraria"},
                                    {"quote": "A sentence that the source never had in any of its pages."}, {"finding": ""}])
def test_without_the_finding_in_the_source_nothing_changes(monkeypatch, change):
    assert ask(monkeypatch, {**ANSWER, **change}) is None


def test_quote_that_does_not_support_the_finding_is_refused(monkeypatch):
    assert ask(monkeypatch, ANSWER, (.2, .7, .1)) is None


@pytest.fixture
def absent(monkeypatch):
    monkeypatch.setattr(extension, "in_source", lambda number, documents: False)


@pytest.mark.parametrize("text,clean", [
    ("However, alter-\nnative interpretations of increased 45 LBA have been noted.", "However, alternative interpretations of increased LBA have been noted."),
    ("details on infrastructure and partici-\npant recruitment 43 can be found in.", "details on infrastructure and participant recruitment can be found in."),
    ("converting macrophages 55 into tumor-associated macro-\nphages (TAMs).", "converting macrophages into tumor-associated macrophages (TAMs)."),
])
def test_line_number_of_the_page_leaves_the_sentence(absent, text, clean):
    assert extension.without_line_numbers(text, ["d1"]) == clean


@pytest.mark.parametrize("text", [
    "The sample had 45 patients with alter-\nnative therapy.",
    "Participants were aged 65 or older in the interven-\ntion group.",
    "We recruited 120 adult patients in the interven-\ntion group.",
    "Foram avaliados 80 idosos no grupo interven-\nção.",
])
def test_numbers_of_the_text_stay(absent, text):
    assert extension.without_line_numbers(text, ["d1"]) == text.replace("-\n", "")


def test_text_without_signs_of_pdf_is_untouched(absent):
    text = "Interpretations of increased 45 LBA have been noted."
    assert extension.without_line_numbers(text, ["d1"]) == text


def test_number_in_the_source_is_not_a_line_number(monkeypatch):
    monkeypatch.setattr(extension, "in_source", lambda number, documents: True)
    assert "45" in extension.without_line_numbers("alter-\nnative interpretations of increased 45 LBA have been noted.", ["d1"])


@pytest.fixture
def deep(monkeypatch):
    """Runs `deep_cited` over a result of the readings. `widened` is what the extension reading answers."""
    from thesys import deep_analysis

    def run(quote, result, widened=None, unresolved=()):
        monkeypatch.setattr(deep_analysis, "read_source", lambda *a, **k: {"evidence": [], "rationale": "x", **result})
        monkeypatch.setattr(extension, "extended_finding", lambda *a: widened)
        monkeypatch.setattr(extension, "absent_names", lambda *a: [])
        claim = {"quote": quote, "claim": quote, "citation": "(A, 2020)"}
        return deep_analysis.deep_cited(RUN, claim, "q", ["d1"], list(unresolved), chosen=None)
    return run


WIDER = {"verdict": "parcial", "evidence": [{"document": "d1", "quote": "x"}], "rationale": "parte"}


def test_supported_claim_that_goes_beyond_the_source_becomes_partial(deep):
    assert deep("O padrão não se restringe às mulheres estudadas.", {"verdict": "sustentada"}, WIDER)["verdict"] == "parcial"


def test_supported_claim_without_widening_words_is_not_reread(deep):
    assert deep("A prevalência foi de 12% nas mulheres.", {"verdict": "sustentada"}, WIDER)["verdict"] == "sustentada"


def test_supported_claim_stays_when_the_reading_finds_no_extension(deep):
    assert deep("Isso vale independentemente de idade.", {"verdict": "sustentada"})["verdict"] == "sustentada"


def test_nothing_quoted_in_the_whole_source_is_outside_its_scope(deep):
    result = deep("A vacina reduziu a febre.", {"verdict": "indeterminada"})
    assert result["verdict"] == "fora do escopo da fonte" and "não encontrou" in result["rationale"]


def test_doubt_with_evidence_or_with_unresolved_reference_stays(deep):
    assert deep("A vacina reduziu a febre.", {"verdict": "indeterminada", "evidence": [{"document": "d1"}]})["verdict"] == "indeterminada"
    assert deep("A vacina reduziu a febre.", {"verdict": "indeterminada"}, unresolved=[("B", "não localizada", [])])["verdict"] == "indeterminada"

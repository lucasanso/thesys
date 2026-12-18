"""Findings extended beyond the source and sentences pasted from a PDF."""
import pytest

from thesys import extension

ROW = {"id": "c1", "document": "d1", "name": "a.pdf", "page": 1, "printed": None, "section": "", "start": 0, "end": 90,
       "review": False, "format": "pdf",
       "text": "In women aged 18 to 34 in Kenya, reproductive coercion was associated with unintended pregnancy."}
RUN = {"project": "p", "id": "r"}
ANSWER = {"extension": "mulheres de todos os países", "finding": "Em mulheres de 18 a 34 anos no Quênia, a coerção "
          "reprodutiva associou-se à gravidez não pretendida.", "starts_from_finding": "sim", "chunk_id": "1", "quote": ROW["text"]}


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


@pytest.mark.parametrize("change", [{"extension": ""}, {"starts_from_finding": "não"},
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

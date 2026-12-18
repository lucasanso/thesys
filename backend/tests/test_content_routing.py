"""Citations that author and year do not settle are decided by what each work says."""
import pytest

from thesys import judgment
from thesys.citations import metadata_match, near_works


def work(key, authors, year):
    return {"id": key, "name": key, "metadata": {"authors": authors, "year": year, "title": key}}


CORPUS = [work("a", "Haogang Zhang; Fu-Jing Wang", 2020), work("b", "Jianing Zhang; Xia Che", 2024),
          work("c", "María C. Turpín; Fernando Pérez-Sánz", 2021), work("d", "Wei Li; Haogang Zhang", 2021)]


@pytest.mark.parametrize("citation, found", [
    ("(ZHANG et al., 2021)", ["a"]), ("(TURPÍN-SEVILLA et al., 2021)", ["c"]), ("(Souza, 2021)", []), ("[3]", [])])
def test_near_works_need_the_first_author_and_a_close_year(citation, found):
    assert near_works(citation, CORPUS) == found


def route(monkeypatch, scores, state, candidates=(), bibliography=""):
    monkeypatch.setattr(judgment, "queries", lambda run, claim, query, ids: [query])
    monkeypatch.setattr(judgment, "cited_passages",
                        lambda run, searches, ids, *args, **kwargs: [{"rerank_score": scores[ids[0]]}])
    run = {"project": "p", "corpus": CORPUS, "bibliography": bibliography}
    marker = "(Zhang et al., 2022)"
    return judgment.route_by_content(run, {"claim": "x", "quote": "x"}, "x", [(marker, state, list(candidates))])


def test_the_work_that_speaks_of_the_claim_is_chosen(monkeypatch):
    ids, reason, tentative = route(monkeypatch, {"a": 4.6, "b": -4.7}, "ambígua", "ab")
    assert ids == ["a"] and "ambígua" in reason and not tentative


def test_two_close_works_are_read_together_and_two_silent_ones_are_not_chosen(monkeypatch):
    assert route(monkeypatch, {"a": 1.2, "b": 1.1}, "ambígua", "ab")[0] == ["a", "b"]
    assert route(monkeypatch, {"a": -4.0, "b": -4.2}, "ambígua", "ab")[0] == []


def test_another_year_needs_a_clear_passage(monkeypatch):
    assert route(monkeypatch, {"a": 4.0, "b": -3.0}, "não localizada") == (
        ["a"], "Autor ou ano da citação difere do cadastro. Confira a fonte selecionada pelo conteúdo.", True)
    assert route(monkeypatch, {"a": -1.2, "b": -3.0}, "não localizada")[0] == []


def test_a_work_listed_in_the_bibliography_is_not_replaced_by_a_similar_one(monkeypatch):
    listed = "ZHANG, H.; WANG, F. Another title about something else. Journal, 2022."
    assert route(monkeypatch, {"a": 4.0, "b": -3.0}, "não localizada", bibliography=listed)[0] == []


@pytest.mark.parametrize("citation, authors", [
    ("(Das, 2024)", "Haridas Kumar Das"), ("(DAS, 2024)", "Das H"), ("(Baskici et al., 2024)", "Çiğdem Baskıcı; Aydan Aytar"),
    ("(Sorensen, 2024)", "Anne Sørensen"), ("(da Silva, 2024)", "João da Silva"), ("(SILVA, 2024)", "Maria Silva")])
def test_surnames_that_looked_like_particles_or_other_letters(citation, authors):
    assert metadata_match(citation, [work("a", authors, 2024), work("b", "Wei Li", 2024)]) == ["a"]


def test_particle_inside_the_name_is_not_the_surname():
    assert metadata_match("(Das, 2024)", [work("a", "Maria das Neves", 2024)]) == []


def test_half_of_a_compound_surname_is_a_candidate_for_the_content():
    corpus = [work("a", "Archana Kumar; Abirami Omprakash", 2023), work("b", "Wei Li; Anil Kumar", 2023)]
    assert near_works("(Prabu Kumar et al., 2023)", corpus) == ["a"]

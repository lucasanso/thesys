"""Failures found by asking the chat many things at once."""
import threading
import time

import pytest

from thesys import db as database, worker
from thesys.chat_answers import shown
from thesys.chat_retrieval import COUNT, evidence_budget, intent_for, query_terms, query_text
from thesys.evidence import normalize
from thesys.loading import load_once


def row(document, number):
    return {"id": f"{document}:{number}", "document": document, "page": number, "text": f"passagem {document} {number}"}


def test_simultaneous_requests_load_a_model_once():
    loads, results = [], []

    @load_once
    def model():
        time.sleep(.05)
        loads.append(1)
        return object()

    threads = [threading.Thread(target=lambda: results.append(model())) for _ in range(6)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert len(loads) == 1 and len(set(map(id, results))) == 1
    model.cache_clear()
    model()
    assert len(loads) == 2


def test_the_leading_article_is_read_further():
    groups = [[row("a", 1), row("b", 1), row("c", 1), row("d", 1)], [row("a", 2), row("a", 3), row("a", 4)]]
    plain = [item["id"] for item in evidence_budget(groups, 4)]
    deep = [item["id"] for item in evidence_budget(groups, 5, leads=["a"])]
    assert plain == ["a:1", "b:1", "c:1", "d:1"]
    assert {"a:1", "a:2", "a:3"} <= set(deep) and "b:1" in deep


@pytest.mark.parametrize("question", ["resuma em uma frase", "explique melhor", "e quais são as limitações disso?"])
def test_a_request_about_the_last_answer_searches_its_subject(question):
    history = [{"question": "Quais os efeitos da ashwagandha sobre o estresse?"}]
    assert "ashwagandha" in query_text(question, history)
    assert query_text("O que é metástase cerebral em astrócitos?", history) == "O que é metástase cerebral em astrócitos?"


def test_requests_without_a_subject_and_library_size():
    for question in ("e aí?", "???", "artigo", "me ajuda com a tese", "🙂🙂"):
        assert not query_terms(question), question
    assert query_terms("BDNF") and query_terms("tuberculose")
    assert COUNT.search(normalize("Quantos artigos tem na minha biblioteca?"))
    assert not COUNT.search(normalize("Quantos artigos foram incluídos na revisão sobre tuberculose?"))


def test_excerpts_are_not_mistaken_for_article_suggestions():
    assert intent_for("Mostre trechos dos artigos sobre hesitação vacinal", False) == "mostrar_trechos"
    assert intent_for("Mostre artigos com trechos sobre hesitação vacinal", False) == "listar_fontes"
    assert shown("conforme [10] e [11, 12]\nno texto [sic]") == "conforme (10) e (11, 12) no texto [sic]"


def test_conversations_run_together_but_each_keeps_its_order():
    database.initialize()
    with database.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name) VALUES ('pc','o','n')")
        conn.execute("DELETE FROM chat_jobs")
        first = database.create_chat_session(conn, "pc")
        conn.execute("UPDATE chat_sessions SET archived_at=CURRENT_TIMESTAMP WHERE id=?", (first,))
        second = database.create_chat_session(conn, "pc")
        for number, session in enumerate((first, first, second)):
            conn.execute("INSERT INTO chat_jobs(id,project,session,request_key,payload,created) VALUES (?,?,?,?,'{}',?)",
                         (f"j{number}", "pc", session, f"k{number}", f"2026-01-01 00:00:0{number}"))
    assert worker.take("chat_jobs")["id"] == "j0"
    assert worker.take("chat_jobs")["id"] == "j2"
    assert worker.take("chat_jobs") is None
    with database.db() as conn:
        conn.execute("UPDATE chat_jobs SET status='completed' WHERE id='j0'")
    assert worker.take("chat_jobs")["id"] == "j1"
    with database.db() as conn:
        conn.execute("DELETE FROM chat_jobs")


def test_a_right_number_is_kept_when_the_local_model_is_unsure(monkeypatch):
    from thesys import chat_grounding
    monkeypatch.setattr(chat_grounding.nli, "enabled", lambda: True)
    source = {"1": {"text": "Data on care seeking were collected. Just 41.9% of newborns sought formal care (95% CI 35.0-48.0). "
                            "The others stayed home."}}

    def check(text, score):
        monkeypatch.setattr(chat_grounding.nli, "classify", lambda pairs: [score] * len(pairs))
        return chat_grounding.verify_answer(text, source, {})

    unsure = (.2, .7, .1)
    kept, rejected = check("Buscaram atendimento formal 41,9% dos recém-nascidos [1].", unsure)
    assert not rejected and kept[0][1] == ["1"] and "número conferido" in kept[0][2]
    assert check("Buscaram atendimento formal 49,1% dos recém-nascidos [1].", unsure)[0] == []
    assert check("Buscaram atendimento formal 41,9% dos recém-nascidos [1].", (.1, .2, .7))[0] == []
    assert check("Os recém-nascidos quase nunca buscaram atendimento formal [1].", unsure)[0] == []
    assert "número" not in check("Buscaram atendimento formal 41,9% dos recém-nascidos [1].", (.97, .02, .01))[0][0][2]


def test_a_vague_request_is_answered_without_a_search(monkeypatch):
    from thesys import chat_answers
    monkeypatch.setattr(chat_answers, "documents_for", lambda project, documents: {"a": {"id": "a", "metadata": {}}})
    monkeypatch.setattr(chat_answers, "recent_turns", lambda *args: [])
    monkeypatch.setattr(chat_answers, "material_id_list", lambda *args: [])
    ask = lambda question: chat_answers.answer("p", "s", question, "pt", ["a"], True, "r", [], None)["text"]
    assert "Sobre qual assunto" in ask("e aí?") and "Sobre qual assunto" in ask("🙂")
    assert "tem 1 documento" in ask("Quantos artigos tem na minha biblioteca?")


@pytest.mark.parametrize("question, subject", [
    ("Sugira artigos sobre buracos negros", "buracos negros"),
    ("O que os artigos da minha biblioteca dizem sobre a taxa Selic?", "a taxa Selic?"),
    ("Sugira artigos da biblioteca para sustentar esta afirmação: A taxa caiu 3%.", "A taxa caiu 3%."),
    ("Mostre trechos dos artigos sobre hesitação vacinal", "hesitação vacinal"),
    ("Me recomende alguns estudos sobre tuberculose", "tuberculose"),
    ("O que é simulação clínica virtual?", "O que é simulação clínica virtual?"),
    ("Quais os efeitos da ashwagandha sobre o estresse?", "Quais os efeitos da ashwagandha sobre o estresse?")])
def test_the_words_of_the_request_are_not_searched(question, subject):
    assert query_text(question, []) == subject


def test_reference_lists_are_not_shown_as_excerpts():
    from thesys.chat_retrieval import reference_list
    assert reference_list("[10] MacDonald NE, et al. Vaccine 2015;33:4161. https://doi.org/10.1 (accessed May 2022).")
    assert not reference_list("Smith et al. found that 40% of 2015 participants hesitated.")


def test_a_comment_on_a_removed_sentence_goes_with_it():
    from thesys.chat_answers import in_order
    text = "A nota foi 4,68 [1]. Esse resultado é elevado. A amostra era pequena."
    assert [row[0] for row in in_order(text, [], ["A nota foi 4,68 [1].", "Esse resultado é elevado.", "A amostra era pequena."])] == ["A amostra era pequena"]


@pytest.mark.parametrize("question,first,expected", [
    ("O que é sarcopenia?", "Também é descrita como uma doença muscular", "Sobre sarcopenia: é descrita como uma doença muscular"),
    ("O que é sarcopenia?", "Essa condição compromete a função motora", "Sobre sarcopenia: essa condição compromete a função motora"),
    ("What is sarcopenia?", "However, it reduces muscle mass", "About sarcopenia: it reduces muscle mass"),
    ("Quais os efeitos do treino?", "Além disso, o treino aumentou a força", "O treino aumentou a força"),
])
def test_answer_does_not_open_in_the_middle(question, first, expected):
    from thesys.chat_answers import whole_opening
    text = f"Uma frase que não foi confirmada [1]. {first} [2]."
    assert whole_opening(question, text, [(first, ["2"], ".")]) == [(expected, ["2"], ".")]


def test_opening_that_the_model_wrote_stays():
    from thesys.chat_answers import whole_opening
    kept = [("Também há perda de força", ["1"], ".")]
    assert whole_opening("O que é sarcopenia?", "Também há perda de força [1]. Outra frase.", kept) == kept
    whole = [("A sarcopenia reduz a força", ["2"], ".")]
    assert whole_opening("O que é sarcopenia?", "Frase removida [1]. A sarcopenia reduz a força [2].", whole) == whole


def test_http_library_is_loaded_before_the_first_request():
    """The OpenAI client fails when another thread is halfway through importing httpx."""
    import subprocess
    import sys
    code = "import sys, thesys.llm; assert hasattr(sys.modules['httpx'], 'Timeout')"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_this_article_names_the_only_one_in_the_library(monkeypatch):
    from thesys import chat_answers
    works = {"a": {"id": "a", "name": "a.pdf", "metadata": {"title": "Adherence to medication in older adults"}}}
    searched = []
    monkeypatch.setattr(chat_answers, "documents_for", lambda project, documents: works)
    monkeypatch.setattr(chat_answers, "recent_turns", lambda *args: [])
    monkeypatch.setattr(chat_answers, "material_id_list", lambda *args: [])
    monkeypatch.setattr(chat_answers, "material_parts", lambda *args: [])
    monkeypatch.setattr(chat_answers, "preflight", lambda project, query, *args: searched.append(query) or [])
    ask = lambda: chat_answers.answer("p", "s", "O que este artigo encontrou?", "pt", ["a"], False, "r", [], None)["text"]
    assert "Sobre qual assunto" not in ask() and "Adherence to medication" in searched[0]
    works["b"] = {"id": "b", "name": "b.pdf", "metadata": {}}
    assert "Sobre qual assunto" in ask()

"""Checks for evidence lost between citation parsing, retrieval and the final reading."""
import pytest

from thesys import chat_answers, chat_grounding, citations, comparison, deep_analysis, judgment, numbers, retrieval, verification
from thesys.evidence import Quote


def test_group_and_last_marker_stay_together_without_borrowing_next_sentence():
    text = ("Os dados (Candal-Pedreira et al., 2022; Silva, 2020) indicam aumento (Santos, 2023). "
            "Outro estudo discorda (Ferreira, 2024).")
    end = text.index(". Outro") + 1
    part = {"page": 2, "start": 90, "text": text}
    result = citations.citation_attribution(part, 0, end, "(Santos, 2023)")
    assert result["citation_origin"] == "explicita"
    corpus = [{"id": name, "metadata": {"authors": name, "year": year}} for name, year in
              [("Candal-Pedreira", 2022), ("Silva", 2020), ("Santos", 2023), ("Ferreira", 2024)]]
    assert citations.resolve_sources(result["citation"], "", corpus) == (["Candal-Pedreira", "Santos", "Silva"], [])
    assert citations.link_citation(text, 0, end)[0] == result["citation"]


def test_numbered_ranges_and_abnt_author_lists_keep_their_boundaries():
    text = "Um levantamento [1–2] confirma os resultados (Silva; Costa, 2020)."
    marker = citations.citation_attribution({"page": 1, "start": 0, "text": text}, 0, len(text))["citation"]
    assert citations.split_citation(marker) == ["[1–2]", "Silva; Costa, 2020"]
    assert not numbers.quantities(text, skip=marker)


def test_first_printed_author_survives_a_wrapped_byline():
    text = "A study of older adults\n\nAnna Silva; Maria da Costa; João de\nSouza; Anna Silva\n\nAbstract"
    assert citations.printed_byline(text) == "Anna Silva; Maria da Costa; João de Souza"
    assert not citations.printed_byline("A study of older adults\n\nIntroduction; data; results")


def row(key, document, text):
    return {"id": key, "document": document, "page": 1, "name": document, "format": "pdf", "review": False,
            "text": text, "start": 0, "end": len(text), "section": "Resultados", "printed": None}


def test_balancing_fetches_an_article_missing_from_the_global_ranking():
    def search(project, query, docs, depth, count, **options):
        if docs == ["b"]:
            return [row("b1", "b", "Another source.")]
        return [row(str(i), "a", "First source.") for i in range(count)]
    found = judgment.cited_passages({"project": "p"}, ["question"], ["a", "b"], 20, 3, search=search)
    assert [item["document"] for item in found] == ["a", "b", "a"]


def test_expansion_spends_budget_on_unread_passages(monkeypatch):
    monkeypatch.delenv("LLM_FIRST_READING_MODEL", raising=False)
    rows = [row(str(i), "a", "Long passage. " * 95) for i in range(15)]
    monkeypatch.setattr(deep_analysis, "retrieve", lambda p, q, ids, n, k, **kwargs: rows[:k])
    seen = []
    def read(run, query, passages, **options):
        seen.append([item["id"] for item in passages])
        return {"verdict": "indeterminada", "scope_match": "incerto", "evidence": [], "rationale": "Insuficiente."}
    monkeypatch.setattr(deep_analysis, "compare_batch", read)
    run = {"project": "p", "corpus": [{"id": "a", "metadata": {"authors": "Silva", "year": 2020}}], "bibliography": ""}
    deep_analysis.analyze_claim(run, {"claim": "Estudo", "quote": "Estudo", "citation": "(Silva, 2020)"})
    assert len(seen) == 3
    assert set(seen[1]) - set(seen[0])
    assert set(seen[2]).isdisjoint(seen[0] + seen[1])


def test_inherited_citation_is_not_settled_by_numbers_or_nli(monkeypatch):
    monkeypatch.delenv("LLM_FIRST_READING_MODEL", raising=False)
    passage = row("a1", "a", "The worldwide rate was 22%.")
    monkeypatch.setattr(deep_analysis, "retrieve", lambda *a, **kw: [passage])
    monkeypatch.setattr(deep_analysis, "compare_batch", lambda *a, **kw: {
        "verdict": "indeterminada", "scope_match": "incerto", "rationale": "Outras condições.",
        "evidence": [{"document": "a", "quote": passage["text"]}]})
    monkeypatch.setattr(verification, "settle_indeterminate", lambda *a: pytest.fail("inherited marker"))
    run = {"project": "p", "corpus": [{"id": "a", "metadata": {"authors": "OPAS", "year": 2023}}], "bibliography": ""}
    claim = {"claim": "No Brasil, 10%.", "quote": "No Brasil, 10%.", "citation": "(OPAS, 2023)", "citation_origin": "herdada"}
    assert deep_analysis.analyze_claim(run, claim)["verdict"] == "indeterminada"


@pytest.mark.parametrize("claim,source", [
    ("Prevalência em homens de 20%", "Prevalence in women was 16%"),
    ("Incidência de 30%", "Prevalence of 15%"),
    ("Brasil com 10%", "Worldwide rate of 15%"),
    ("Grupo controle com 50%", "Intervention arm: 35%"),
    ("Dose de 30 mg", "Distance of 10 m"),
])
def test_unrelated_quantities_do_not_establish_a_conflict(claim, source):
    assert not numbers.compare(claim, source)[1]


def test_units_and_magnitudes_are_preserved():
    assert numbers.compare("Prevalência de 12%", "12 patients, prevalence 25%")[1]
    assert numbers.compare("Taxa de 1%", "Rate 100%")[1]
    assert numbers.compare("Após 6 anos", "After a 12-year period")[1]
    assert numbers.compare("Foram avaliados 3 grupos", "We tested 2 groups")[1]
    assert numbers.compare("Pessoas de 70 anos", "People aged 70") == ([], [])


def test_uncited_contradiction_is_a_warning_without_suggesting_a_source(monkeypatch):
    source = row("a1", "a", "The trial reported 7% instead of 20%.")
    monkeypatch.setattr(judgment, "retrieve", lambda *a, **kw: [source])
    monkeypatch.setattr(judgment, "score_candidates", lambda *a: ("a", {}))
    monkeypatch.setattr(judgment, "compare_batch", lambda *a, **kw: {
        "verdict": "contraditória", "scope_match": "direto",
        "evidence": [{"document": "a", "quote": source["text"]}]})
    monkeypatch.setattr(verification, "independent_checks", lambda *a: {
        "inference": {"contradiction": .98, "entailment": .01}})
    result = judgment.verify_uncited({"project": "p", "corpus": [{"id": "a", "metadata": {}}]},
                                     {"claim": "O ensaio encontrou 20%.", "quote": "O ensaio encontrou 20%."})
    assert result["verdict"] == "sem atribuição" and not result["citation_documents"]
    assert "possível contradição" in result["issue_types"] and result["evidence"]


def test_chat_does_not_restore_a_rejected_claim_as_free_text():
    text = "O valor foi 90% [9]. A explicação continua."
    kept, rejected = chat_grounding.verify_answer(text, {}, {})
    assert chat_answers.in_order(text, kept, rejected) == [("A explicação continua", [], ".")]


def test_greeting_skips_retrieval_and_provider(monkeypatch):
    monkeypatch.setattr(chat_answers, "documents_for", lambda *a: pytest.fail("unexpected search"))
    response = chat_answers.answer_chat("p", "s", "Olá, você pode me ajudar?", "português", [], True, "r")
    assert response["text"].startswith("Olá!") and not response["documents"]


def test_chat_confirms_a_fact_in_a_shorter_window(monkeypatch):
    text = "A amostra incluiu pessoas idosas. " + "Foram coletados outros dados. " * 22
    monkeypatch.setattr(chat_grounding.nli, "enabled", lambda: True)
    monkeypatch.setattr(chat_grounding.nli, "classify", lambda pairs: [
        (.97, .02, .01) if "idosas" in source and len(source) < 300 else (.1, .85, .05) for source, _ in pairs])
    kept, rejected = chat_grounding.verify_answer("O estudo incluiu idosos. [1]", {"1": {"text": text}}, {})
    assert kept and not rejected


def test_short_scientific_sentence_is_searchable_but_page_numbers_are_not():
    text = "Page 2\nThe trial involved 25 older adults.\n88"
    assert [r[-1] for r in retrieval.chunks([{"number": 1, "text": text}])] == ["The trial involved 25 older adults."]


def test_a_swapped_chunk_must_match_one_literal_passage_in_the_same_document():
    text = "The study investigated the effect in 240 adults."
    item = Quote(chunk_id="1", quote=text)
    aliases = {"1": row("a1", "a", "Methods and inclusion criteria."),
               "2": row("b2", "b", text)}
    assert comparison.cited_quote(item, aliases).chunk_id == "a1"
    aliases["3"] = row("a3", "a", text)
    assert comparison.cited_quote(item, aliases).chunk_id == "a3"
    aliases["4"] = row("a4", "a", text)
    assert comparison.cited_quote(item, aliases).chunk_id == "a1"


def test_main_reader_sees_best_hit_even_if_first_reader_gave_up(monkeypatch):
    monkeypatch.setenv("LLM_FIRST_READING_MODEL", "small")
    source = row("a1", "a", "The study included 45 adults.")
    monkeypatch.setattr(deep_analysis, "retrieve", lambda *a, **kw: [source])
    calls = []
    def read(run, query, passages, **options):
        calls.append((options["purpose"], passages[0]["id"]))
        if len(calls) == 1:
            return {"verdict": "indeterminada", "scope_match": "incerto", "evidence": [], "rationale": "Dúvida"}
        return {"verdict": "sustentada", "scope_match": "direto", "rationale": "Confere.", "needs_review": False,
                "missing_information": [], "evidence": [{"document": "a", "quote": source["text"]}]}
    monkeypatch.setattr(deep_analysis, "compare_batch", read)
    run = {"project": "p", "corpus": [{"id": "a", "metadata": {"authors": "Silva", "year": 2020}}], "bibliography": ""}
    claim = {"claim": "Foram 45 adultos.", "quote": "Foram 45 adultos.", "citation": "(Silva, 2020)"}
    assert deep_analysis.analyze_claim(run, claim)["verdict"] == "sustentada"
    assert calls == [("deep_analysis_first", "a1"), ("deep_analysis", "a1")]


def test_quantities_have_compatible_units_and_proportions():
    assert numbers.compare("1%", "1")[0]
    assert not numbers.compare("1%", "0.01")[0]
    assert numbers.compare("8 modelos", "10 statistical models")[1]
    assert numbers.compare("Cluster 2", "Cluster 1")[1]
    assert numbers.compare("38 a 79 anos", "75 to 79 years")[1]


def test_chat_does_not_keep_unverified_numbers_or_invalid_references():
    text = "A taxa foi 23%. Foi confirmado [99, 78]. Em outras palavras, faltam dados."
    kept, rejected = chat_grounding.verify_answer(text, {}, {})
    assert chat_answers.in_order(text, kept, rejected) == [("Em outras palavras, faltam dados", [], ".")]


def test_chat_retries_a_lost_definition_but_not_a_rejected_aside():
    valid = "O estudo acompanhou a população adulta [1]."
    invalid = "O estudo durou oito anos [2]."
    knowledge = {"1": {"text": "O estudo acompanhou a população adulta."}}
    for text, expected in [(invalid + " " + valid, True), (valid + " " + invalid, False)]:
        kept, rejected = chat_grounding.verify_answer(text, knowledge, {})
        assert chat_answers.needs_retry({"text": text}, kept, rejected) == expected


def test_chat_completes_in_order_while_audit_is_busy(tmp_path, monkeypatch):
    import threading
    import time
    from thesys import db, worker

    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(worker, "DATA", tmp_path)
    monkeypatch.setattr(worker, "setup_logging", lambda: None)
    monkeypatch.setattr(retrieval, "prewarm", lambda: None)
    db.initialize()
    with db.db() as conn:
        conn.execute("INSERT INTO projects(id, owner, name) VALUES ('p', 'tester', 'Teste')")
        session = db.create_chat_session(conn, "p")

    busy, release = threading.Event(), threading.Event()
    next_job = worker.process_once

    class EndWork(Exception):
        pass

    def hold_audit(lane):
        if lane == "audit":
            busy.set()
            release.wait(5)
            raise EndWork
        return next_job(lane)

    def run_worker():
        try:
            worker.work_loop("audit", "test.lock")
        except EndWork:
            pass

    monkeypatch.setattr(worker, "process_once", hold_audit)
    thread = threading.Thread(target=run_worker)
    thread.start()
    try:
        assert busy.wait(2)
        with db.db() as conn:
            for i, question in enumerate(("Olá", "Bom dia")):
                payload = db.dump({"question": question, "language": "pt", "documents": []})
                conn.execute("INSERT INTO chat_jobs(id,project,session,request_key,payload) VALUES (?,'p',?,?,?)",
                             (str(i), session, str(i), payload))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with db.db() as conn:
                questions = [row[0] for row in conn.execute(
                    "SELECT question FROM chat JOIN chat_jobs ON turn=chat.id WHERE status='completed' ORDER BY turn")]
            if len(questions) == 2:
                break
            time.sleep(.05)
        assert questions == ["Olá", "Bom dia"] and thread.is_alive()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()


def test_one_changed_number_in_a_parallel_sentence_is_a_conflict():
    swapped = numbers.swapped_value
    assert swapped("Nos modelos 1 e 1, a associação persistiu", "Nos \nmodelos 1 e 2, a associação persistiu") == {
        "thesis": "1", "source": ["2"]}
    assert swapped("Aumento de IL-4 e IL-4", "production of IL-4 and\nIL-10 is observed")["source"] == ["10"]
    assert swapped("OR 9,67 e 13,47 (Silva, 2020)", "Older text. OR 9.67 and 5.39", citation="(Silva, 2020)")["thesis"] == "13,47"
    # Same numbers, another order, another amount of numbers, names with digits or another group: nothing to report.
    assert not swapped("OR 9,67 e 5,39", "OR 9.67 and 5.39")
    assert not swapped("Entre 12 e 30 pacientes", "30 patients in 12 centres")
    assert not swapped("Foram 12 e 30", "We had 12, 31 and 45")
    assert not swapped("IGF1 e FI34 em 12 casos", "IGF1 and FI35 in 12 cases")
    assert not swapped("Homens: 12% e 30%", "Women: 12% and 31%")


def test_aligned_conflict_decides_unless_inference_confirms(monkeypatch):
    from thesys import verification
    result = {"verdict": "parcial", "needs_review": False, "missing_information": []}
    checks = {"conflicts": [{"thesis": "1", "source": ["2"]}], "missing_numbers": [], "aligned": True,
              "inference": {"entailment": .2, "contradiction": .3}}
    assert verification.apply_checks(result, checks)[0]["verdict"] == "contraditória"
    checks["inference"] = {"entailment": .98, "contradiction": .01}
    assert verification.apply_checks(result, checks)[0]["verdict"] == "parcial"
    # A supported reading still needs the NLI model to agree before becoming a contradiction.
    checks["inference"] = {"entailment": .2, "contradiction": .05}
    assert verification.apply_checks({**result, "verdict": "sustentada"}, checks)[0]["verdict"] == "parcial"


def test_out_of_scope_reading_yields_to_a_parallel_sentence():
    from thesys import verification
    quote = {"document": "a", "quote": "for the 70s, 80s and 90s age groups"}
    claim = {"claim": "décadas de 70, 200 e 90", "quote": "décadas de 70, 200 e 90", "citation": ""}
    result = {"verdict": "fora do escopo da fonte", "scope_match": "incompatível", "evidence": [quote],
              "needs_review": True, "missing_information": []}
    assert verification.verify_result(claim, result)[0]["verdict"] == "contraditória"
    elsewhere = {"document": "a", "quote": "the 200 participants"}
    assert verification.verify_result(claim, {**result, "evidence": [quote, elsewhere]})[0]["verdict"] != "contraditória"

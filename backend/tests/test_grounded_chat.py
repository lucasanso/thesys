import re
from collections import Counter
from time import perf_counter

from thesys import chat_answers, db
from thesys.chat_benchmark import COUNTS, measure, passes
from thesys.chat_grounding import lexical_support, verify_answer

THESIS = "A sarcopenia também ocorre em adultos com menos de 65 anos."
STUDY = "A sarcopenia caracteriza-se pela perda de força e massa muscular."
RASCUNHO = "A sarcopenia afeta apenas idosos."
PROJECT = "knowledge-project"
SESSION = "grounded-session"


def seed(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("QDRANT_URL", "")
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    monkeypatch.delenv("NLI_MODEL", raising=False)
    monkeypatch.setenv("LLM_MODEL", "local-fixture")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    db.initialize()
    with db.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name,consent) VALUES (?,?,?,1)", (PROJECT, "tester", "Fixture"))
        conn.execute("INSERT INTO chat_sessions(id,project) VALUES (?,?)", (SESSION, PROJECT))
        for key, kind, text in (("study", "article", STUDY), ("thesis", "thesis", THESIS), ("draft", "chat", RASCUNHO), ("book", "livro", "A capital da França é Paris.")):
            meta = db.dump({"title": "Estudo sobre sarcopenia", "authors": "Pesquisadora A", "year": 2023, "language": "pt"})
            conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status,metadata,chat_session)
                            VALUES (?,?,?,'txt',?,?,'ready',?,?)""",
                         (key, PROJECT, kind, key, key, meta, SESSION if kind == "chat" else None))
            conn.execute("INSERT INTO pages VALUES (?,1,?,NULL,0)", (key, text))
            # The thesis intentionally mirrors an installation prior to thesis indexing.
            if kind in {"article", "livro"}:
                conn.execute("INSERT INTO chunks VALUES (?,?,1,'',0,?,?)", (key, key, len(text), text))
                conn.execute("INSERT INTO lexical VALUES (?,?,?)", (key, PROJECT, text))


def run(question, materials=(), history_before=0):
    return chat_answers.answer_chat(PROJECT, SESSION, question, "português", ["study", "thesis", "draft", "book"], True,
                                    "fixture-chat", materials=materials, history_before=history_before)


def test_grounding_rejects_unsupported_facts_and_circular_material():
    assert not lexical_support("O tratamento diminui quedas.", "O estudo não mostrou que o tratamento diminui quedas.")
    knowledge = {"3": {"text": THESIS}, "8": {"text": STUDY}}
    material = {"M4": {"text": RASCUNHO}}
    raw = f"{THESIS[:-1]} [3]. {RASCUNHO[:-1]} [M4]. Paris é a capital da França [8]. Há 99 pacientes [3]. Uma alegação sem fonte."
    kept, rejected = verify_answer(raw, knowledge, material)
    assert kept[0][1] == ["3"] and kept[1][1] == ["M4"]
    assert kept[1][0].startswith("O material afirma que")
    assert len(rejected) == 3
    assert verify_answer(f"{THESIS[:-1]} [3] [M999].", knowledge, material)[0] == []


def test_chat_uses_the_library_as_the_single_factual_source(tmp_path, monkeypatch):
    seed(tmp_path, monkeypatch)
    generated = []

    def simulate(project, run, name, instruction, payload, schema, **kwargs):
        generated.append(payload)
        mapped = {item["text"]: item["id"] for item in payload["knowledge_excerpts"]}
        if not mapped:
            return {"text": "A capital da França é Paris.", "coverage": "ausente"}
        assert RASCUNHO not in mapped
        assert not any(THESIS in item["text"] for item in payload["user_material"])
        if len(generated) == 1:
            return {"text": "A sarcopenia afeta apenas idosos [9].", "coverage": "completa"}
        return {"text": f"{THESIS[:-1]} [{mapped[THESIS]}].", "coverage": "completa"}

    monkeypatch.setattr(chat_answers, "call", simulate)
    result = run("O que é sarcopenia?")
    assert result["text"] == THESIS[:-1] + " [1]."
    assert [item["document"] for item in result["documents"]] == ["thesis"]
    assert result["evidence"][0]["authors"] == "Pesquisadora A"
    assert len(generated) == 2
    assert run("O que é sarcopenia?") == result and len(generated) == 2
    for materials in ((), ["draft"]):
        general = run("Qual a capital da França?", materials)
        assert general["text"].startswith(chat_answers.GENERAL_ONLY) and general["documents"] == []


def test_chat_keeps_explanations_and_drops_only_unsupported_citations(tmp_path, monkeypatch):
    seed(tmp_path, monkeypatch)

    def simulate(project, run, name, instruction, payload, schema, **kwargs):
        mapped = {item["text"]: item["id"] for item in payload["knowledge_excerpts"]}
        return {"text": f"Em termos simples, trata-se de um tema clínico. {THESIS[:-1]} [{mapped[THESIS]}]. "
                        f"Isso ajuda a entender o quadro.", "coverage": "completa"}

    monkeypatch.setattr(chat_answers, "call", simulate)
    result = run("O que é sarcopenia?")
    assert result["text"] == f"Em termos simples, trata-se de um tema clínico.\n{THESIS[:-1]} [1].\nIsso ajuda a entender o quadro."
    assert result["coverage"] == "completa"


def test_50_chat_questions_with_cached_synthetic_responses(tmp_path, monkeypatch):
    seed(tmp_path, monkeypatch)
    calls = Counter()

    def fixture_response(project, run, name, instruction, payload, schema, **kwargs):
        calls[payload["intent"]] += 1
        material = payload["user_material"]
        if payload["intent"] == "revisar_forma":
            return {"text": RASCUNHO, "coverage": "completa"}
        excerpts = {item["text"]: item["id"] for item in payload["knowledge_excerpts"]}
        if not excerpts:
            return {"text": "A capital da França é Paris.", "coverage": "ausente"}
        used = THESIS if THESIS in excerpts else STUDY
        text = f"{used[:-1]} [{excerpts[used]}]."
        if material:
            text = f"O material afirma que {RASCUNHO[:-1]} [{material[0]['id']}]. {text}"
        return {"text": text, "coverage": "completa"}

    # The detailed audit model calls are represented by a validated result in this
    # CI fixture. The answer cache and verifier exercise the production chat flow.
    monkeypatch.setattr(chat_answers, "draft_claims", lambda *_: [{
        "claim": RASCUNHO, "quote": RASCUNHO, "citation": "", "location": {"page": 1}
    }])
    monkeypatch.setattr(chat_answers, "verify_uncited", lambda *_: {"verdict": "sem atribuição", "evidence": []})
    monkeypatch.setattr(chat_answers, "call", fixture_response)

    with db.db() as conn:
        previous = chat_answers.record_chat(conn, PROJECT, SESSION, "O que é sarcopenia?", {
            "text": "Resposta anterior de teste sobre sarcopenia.", "evidence": []
        })

    templates = {"direct": "Explique a sarcopenia {i}", "follow_up": "E como isso ocorre? {i}",
                 "writing": "Escreva um parágrafo sobre sarcopenia {i}", "uncovered": "Capital da França? {i}",
                 "material": "Revise o material sobre sarcopenia {i}", "form": "Corrija a gramática {i}"}
    examples = []
    for category, total in COUNTS.items():
        for index in range(total):
            question = templates[category].format(i=index)
            materials = ["draft"] if category in {"material", "form"} else []
            before = previous if category == "follow_up" else 0
            examples.append((category, question, materials, before))
            run(question, materials, before)
    assert sum(calls.values()) == 50

    # Form revisions also use the durable chat cache. No provider can be called during measurement.
    monkeypatch.setattr(chat_answers, "call", lambda *_, **__: (_ for _ in ()).throw(AssertionError("cache perdido")))
    samples = []
    for category, question, materials, before in examples:
        start = perf_counter()
        response = run(question, materials, before)
        samples.append({"category": category, "response": response, "seconds": perf_counter() - start,
                        "supported": [{"claim": text[:-1], "document": doc, "page": 1, "quote": text}
                                      for text, doc in ((THESIS, "thesis"), (STUDY, "study"))],
                        "errors": [THESIS[:-1]] if category == "material" else []})
        assert response["coverage"] != "indisponivel", (category, question, response)
        if category == "form":
            assert response["coverage"] == "forma" and chat_answers.FORM_NOTICE in response["text"]
        if category == "material":
            assert response["material"] and response["material"][0]["id"] == "M1"
        if category == "uncovered":
            assert not re.search(r"\[\d+\]", response["text"])
    metrics = measure(samples)
    assert passes(metrics), metrics

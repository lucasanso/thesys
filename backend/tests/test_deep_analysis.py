import csv
import io
import json
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from thesys import api, audit, comparison, db, deep_analysis, judgment, llm, retrieval, worker

AUTH = {"Authorization": "Bearer local-test-deep-analysis-token-a"}
CLAIM = "Os voluntários tiveram melhora de 30% na acurácia."
EVIDENCE = "The volunteers achieved a 7% increase in accuracy during the trial."
DIRECT_SCOPE = {"population": "direto", "measure": "direto", "conditions": "direto"}


def configure(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("THESYS_USERS", db.dump({"local": AUTH["Authorization"][7:]}))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("RERANKER_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)


def test_uncited_english_evidence_is_a_suggestion_and_never_a_contradiction(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "fixture")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "local-fixture")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_PRICE_INPUT", "0")
    monkeypatch.setenv("LLM_PRICE_OUTPUT", "0")
    captured = []

    def complete(**request):
        payload = json.loads(request["messages"][1]["content"])
        captured.append(payload)
        if "thesis_excerpt" in payload:
            anchor = payload["thesis_excerpt"][0]["id"]
            result = {"claims": [{"first_span": anchor, "last_span": anchor, "claim": CLAIM, "citation": ""}]}
        elif "knowledge_excerpts" in payload:
            assert payload["knowledge_excerpts"] == []
            result = {"text": "Uma opção de título é Avaliação das medidas no estudo.", "coverage": "ausente"}
        elif "excerpts" in payload:
            assert payload["excerpts"] == []
            result = {"text": "Uma opção de título é Avaliação das medidas no estudo."}
        elif set(payload) == {"claim"}:
            result = {"query": "The volunteers improved accuracy by 30%."}
        else:
            row = next(item for item in payload["sources"] if EVIDENCE in item["text"])
            result = {"verdict": "contraditória", "rationale": "O artigo indica aumento de 7%, enquanto o trecho afirma 30%.",
                      "recommendation": "Confira o valor antes de citar o artigo.", "evidence": [{"chunk_id": row["chunk_id"], "quote": EVIDENCE}],
                      "needs_review": True, "issue_types": [], "missing_information": [],
                      "scope_checks": {**DIRECT_SCOPE, "result_form": "percentuais pontuais"}}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=60, completion_tokens=20),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: sdk)

    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Verificação bilíngue"}).json()["id"]
        path = f"/projects/{project}"
        assert client.patch(path, json={"consent": True}).is_success
        general = client.post(path + "/chat", headers={"Accept": "application/json"}, json={"question": "Sugira um título"}).json()
        assert "Não encontrei esse assunto" in general["text"] and general["evidence"] == []
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), EVIDENCE)
            content = pdf.tobytes()
        article = client.post(path + "/documents", files={"files": ("english.pdf", content, "application/pdf")}).json()["documents"][0]["id"]
        target = client.post(path + "/analysis/text", json={"name": "Texto em português", "text": CLAIM}).json()["id"]
        assert worker.process_once() and worker.process_once()
        with db.db() as conn:
            candidate = conn.execute("SELECT id FROM chunks WHERE document=?", (article,)).fetchone()[0]

        def semantic(project_id, query, documents, limit):
            assert project_id == project and documents == [article]
            searched.append(query)
            return [candidate]

        searched = []
        monkeypatch.setattr(retrieval, "semantic_ids", semantic)
        monkeypatch.setattr(judgment, "score_candidates", lambda query, rows: (article, {}))
        queued = client.post(path + "/analysis", json={"document": target, "material_kind": "thesis", "language": "pt"})
        assert queued.status_code == 202
        assert worker.process_once()
        run = f"/audits/{queued.json()['id']}"
        report = client.get(run + "/results").json()
        assert report["status"] == "completed" and report["scope"]["mode"] == "deep"
        assert report["scope"]["material_kind"] == "thesis" and report["scope"]["language"] == "pt"
        assert report["comparison"]["verdict"] == "sem atribuição"
        finding, = report["results"]
        assert finding["quote"] == CLAIM and finding["location"]["end"] == len(CLAIM)
        assert finding["evidence"] == [] and finding["confidence"]["score"] is None
        assert finding["complementary"][0]["document"] == article
        assert finding["hallucination_risk"] is None
        assert report["style"]["results"][0]["estimate"] is None
        assert client.get(path + "/audits").json()[0]["scope"]["language"] == "pt"
        assert len(client.get(path + "/chat").json()) == 1
        # The uncited claim is searched in Portuguese and in its English translation, as cited claims are.
        assert any("voluntários" in query for query in searched) and any("volunteers" in query for query in searched)
        assert len(captured) == 4


def test_resuming_an_extraction_with_invalid_locations_keeps_valid_claims_and_finishes(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "fixture")
    valid = "A segunda página apresenta os métodos usados na análise."
    unaffected = "O terceiro trecho descreve os instrumentos usados na pesquisa."
    invalid_claim = "A taxa foi de 99% no grupo monitorado."
    invalid = {"claim": invalid_claim, "first_span": "0", "last_span": "0", "citation": ""}
    attempts = []
    retry_started = False

    def extract(project, run, name, instruction, payload, schema, **_):
        attempts.append(payload["thesis_excerpt"])
        if retry_started or unaffected in payload["thesis_excerpt"][0]["text"]:
            return {"claims": [{"claim": payload["thesis_excerpt"][0]["text"], "first_span": "1", "last_span": "1",
                                "citation": ""}]}
        if payload["thesis_excerpt"][0]["text"].startswith("A taxa"):
            return {"claims": [invalid]}
        return {"claims": [{"claim": valid, "first_span": "1", "last_span": "1", "citation": "Autor inexistente, 2020"},
                           invalid]}

    monkeypatch.setattr(audit, "call", extract)
    monkeypatch.setattr(deep_analysis, "retrieve", lambda *args, **kwargs: [])

    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Recuperação de extração"}).json()["id"]
        path = f"/projects/{project}"
        assert client.patch(path, json={"consent": True}).is_success
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), "A amostra incluiu quarenta voluntários durante o experimento.")
            article = pdf.tobytes()
        client.post(path + "/documents", files={"files": ("artigo.pdf", article, "application/pdf")}).raise_for_status()
        assert worker.process_once()
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), "A taxa foi de 10% no grupo monitorado durante a intervenção.")
            pdf.new_page().insert_text((45, 70), valid)
            pdf.new_page().insert_text((45, 70), unaffected)
            target = pdf.tobytes()
        upload = client.post(path + "/analysis/documents", files={"files": ("tese.pdf", target, "application/pdf")})
        document = upload.raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        queued = client.post(path + "/analysis", json={"document": document, "material_kind": "thesis"})
        report = f"/audits/{queued.json()['id']}"

        def previous_failure(*args):
            raise llm.Paused("A extração de afirmações retornou localizações inválidas.")

        with monkeypatch.context() as previous:
            previous.setattr(worker, "draft_claims", previous_failure)
            assert worker.process_once()
        assert client.get(report + "/results").json()["status"] == "paused"
        assert client.post(report + "/resume").status_code == 202 and worker.process_once()
        result = client.get(report + "/results").json()
        assert result["status"] == "concluida_com_pendencias" and result["pages_processed"] == 3
        assert len(attempts) == 3
        pending = [row for row in result["results"] if row.get("extraction_status") == "localizacao_nao_confirmada"]
        assert {row["location"]["page"] for row in pending} == {2}
        assert all(row["verdict"] == "indeterminada" and not row["evidence"] and row["needs_review"] for row in pending)
        grounded, = [row for row in result["results"] if row["location"]["page"] == 2 and row not in pending]
        assert grounded["quote"] == valid and grounded["location"]["page"] == 2 and grounded["citation"] == ""
        recovered, = [row for row in result["results"] if row["location"]["page"] == 1]
        assert recovered["extraction_status"] == "trecho_original" and "10%" in recovered["quote"]
        assert recovered["verdict"] == "sem atribuição"
        assert invalid_claim not in client.get(report + "/export/json").text
        reused, = [row for row in result["results"] if row["location"]["page"] == 3]
        reviewed = client.put(report + f"/results/{reused['claim_id']}/review",
                              json={"verdict": "indeterminada", "note": "Conferência humana."}).raise_for_status().json()
        retry_started = True
        created = client.post(report + "/retry-locations?part=1")
        assert created.status_code == 202 and created.json()["id"] != queued.json()["id"]
        assert client.post(report + "/retry-locations?part=1").json() == created.json()
        assert worker.process_once()
        fixed = client.get(f"/audits/{created.json()['id']}/results").json()
        assert fixed["status"] == "completed" and fixed["pages_processed"] == 3
        assert len(attempts) == 4
        assert [row["extraction_status"] for row in fixed["results"] if row.get("extraction_status")] == ["trecho_original"]
        copied, = [row for row in fixed["results"] if row["location"]["page"] == 3]
        assert copied["review"] == reviewed
        assert [row["extraction_status"] for row in client.get(report + "/results").json()["results"]
                if row.get("extraction_status") == "localizacao_nao_confirmada"] == ["localizacao_nao_confirmada"]


def test_six_numbered_excerpts_reach_rag_without_copying_the_target_verbatim(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(judgment, "score_candidates",
                        lambda query, rows: (rows[0]["document"] if rows else None, {}))
    for key, value in {"LLM_MODEL": "fixture", "LLM_BASE_URL": "https://example.test/v1", "LLM_API_KEY": "local-fixture",
                       "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(key, value)
    source = "O ensaio Cedrom registrou taxas entre 11% e 16% nas seis medições consecutivas."
    excerpts = [f"No ensaio Cedrom, a medição {number} registrou uma taxa de {number + 10}%." for number in range(1, 7)]
    extract_calls = []
    comparisons = []

    def complete(**request):
        payload = json.loads(request["messages"][1]["content"])
        schema = request["response_format"]["json_schema"]["schema"]
        if "thesis_excerpt" in payload:
            extract_calls.append(payload)
            props = schema["properties"]["claims"]["items"]["properties"]
            assert "quote" not in props
            passage = next(span for span in payload["thesis_excerpt"] if "registrou" in span["text"])
            assert passage["id"] in props["first_span"]["enum"] and passage["id"] != "1"
            result = {"claims": [{"first_span": passage["id"], "last_span": passage["id"],
                                  "claim": passage["text"].replace("registrou uma taxa de", "mediu"),
                                  "citation": passage["text"]}]}
        else:
            comparisons.append(payload["material"])
            evidence = next(row for row in payload["sources"] if source in row["text"])
            result = {"verdict": "sustentada", "rationale": "A taxa está no intervalo registrado nas medições do ensaio.",
                      "recommendation": "", "needs_review": False, "issue_types": [], "missing_information": [],
                      "evidence": [{"chunk_id": evidence["chunk_id"], "quote": source}],
                      "scope_checks": {**DIRECT_SCOPE, "result_form": "outro"}}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    monkeypatch.setattr(llm, "OpenAI", lambda **_: sdk)
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Seis trechos com localização"}).json()["id"]
        path = f"/projects/{project}"
        assert client.patch(path, json={"consent": True}).is_success
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((45, 70), source)
            article = pdf.tobytes()
        client.post(path + "/documents", files={"files": ("cedrom.pdf", article, "application/pdf")}).raise_for_status()
        assert worker.process_once()
        with pymupdf.open() as pdf:
            for excerpt in excerpts:
                pdf.new_page().insert_text((45, 70), "Resultados do ensaio.\n" + excerpt)
            thesis = pdf.tobytes()
        uploaded = client.post(path + "/analysis/documents", files={"files": ("tese.pdf", thesis, "application/pdf")})
        document = uploaded.raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        queued = client.post(path + "/analysis", json={"document": document, "material_kind": "thesis"})
        report = f"/audits/{queued.raise_for_status().json()['id']}"
        assert worker.process_once()
        result = client.get(report + "/results").json()
        assert result["status"] == "completed" and result["pages_processed"] == 6
        assert result["usage"]["calls"] == 12 and len(extract_calls) == len(comparisons) == 6
        assert [row["quote"] for row in result["results"]] == excerpts
        for page, row in enumerate(result["results"], 1):
            location = row["location"]
            text = client.get(f"/documents/{document}/pages/{page}").json()["text"]
            assert location["page"] == page and text[location["start"]:location["end"]] == row["quote"]
            assert row["verdict"] == "sustentada" and row["evidence"][0]["quote"] == source and row["citation"] == ""
        exported = list(csv.DictReader(io.StringIO(client.get(report + "/export/csv").raise_for_status().text)))
        assert [row["target_excerpt"] for row in exported] == excerpts
        assert all(row["scope_match"] == "direto" for row in exported)
        assert client.get(report + "/export/json").is_success


def test_eight_unlocated_pdf_passages_reach_rag_when_reprocessed(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(judgment, "score_candidates",
                        lambda query, rows: (rows[0]["document"] if rows else None, {}))
    for key, value in {"LLM_MODEL": "fixture", "LLM_BASE_URL": "https://example.test/v1", "LLM_API_KEY": "local-fixture",
                       "LLM_BUDGET_USD": "1", "LLM_PRICE_INPUT": "0", "LLM_PRICE_OUTPUT": "0"}.items():
        monkeypatch.setenv(key, value)
    source_text = "No ensaio Marfim, a acurácia dos adultos aumentou 15% em relação ao valor inicial."
    targets = {
        f"Na análise {index} do ensaio Marfim, a acurácia dos adultos subiu {rate}% ante o valor inicial.":
            "sustentada" if rate == 15 else "contraditória"
        for index, rate in enumerate([15, 30, 15, 30, 15, 30, 15], 1)
    }
    targets["No ensaio Marfim, a memória dos adultos melhorou em relação ao valor inicial."] = "indeterminada"
    compared = set()

    def complete(**request):
        payload = json.loads(request["messages"][1]["content"])
        if "thesis_excerpt" in payload:
            text = payload["thesis_excerpt"][0]["text"]
            # Exercise an unusable response from the provider and invalid coordinates in valid JSON.
            result = None if targets[text] == "sustentada" else {
                "claims": [{"claim": "A taxa foi de 99%.", "first_span": "0", "last_span": "0", "citation": ""}]
            }
        else:
            assert payload["original_excerpt"] is True and "target_excerpt" not in payload
            text = payload["material"]
            compared.add(text)
            row = next(item for item in payload["sources"] if source_text in item["text"])
            scope = {**DIRECT_SCOPE, "measure": "incompatível"} if targets[text] == "indeterminada" else DIRECT_SCOPE
            result = {"verdict": targets[text], "rationale": "O artigo informa um aumento de 15% na acurácia.",
                      "recommendation": "", "needs_review": False, "issue_types": [], "missing_information": [],
                      "evidence": [{"chunk_id": row["chunk_id"], "quote": source_text}],
                      "scope_checks": {**scope, "result_form": "outro" if targets[text] == "indeterminada" else "percentuais pontuais"}}
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20),
                               choices=[SimpleNamespace(message=SimpleNamespace(
                                   content=json.dumps(result) if result is not None else None))])

    def old_extraction(run, part):
        return audit.draft_claims({**run, "scope": {**run["scope"], "mode": "audit"}}, part)

    monkeypatch.setattr(llm, "OpenAI", lambda **_: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))

    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Recuperação do documento"}).json()["id"]
        path = f"/projects/{project}"
        client.patch(path, json={"consent": True}).raise_for_status()
        with pymupdf.open() as article:
            article.new_page().insert_text((24, 40), source_text)
            response = client.post(path + "/documents", files={"files": ("marfim.pdf", article.tobytes(), "application/pdf")})
            article_id = response.raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        with pymupdf.open() as thesis:
            for original in targets:
                thesis.new_page().insert_text((24, 40), original)
            response = client.post(path + "/analysis/documents", files={"files": ("tese.pdf", thesis.tobytes(), "application/pdf")})
            document = response.raise_for_status().json()["documents"][0]["id"]
        assert worker.process_once()
        queued = client.post(path + "/analysis", json={"document": document, "material_kind": "thesis"}).raise_for_status().json()
        original_report = f"/audits/{queued['id']}"
        with monkeypatch.context() as historical:
            historical.setattr(worker, "draft_claims", old_extraction)
            assert worker.process_once()
        previous = client.get(original_report + "/results").json()
        assert previous["metrics"]["counts"]["indeterminada"] == 8 and not compared
        rerun = client.post(original_report + "/retry-locations").raise_for_status().json()
        assert worker.process_once()
        report = client.get(f"/audits/{rerun['id']}/export/json").raise_for_status().json()
        assert report["pages_processed"] == 8 and report["corpus_size"] == 1
        assert report["metrics"]["coverage"] == 50 and compared == set(targets)
        with db.db() as conn:
            pages = {row["number"]: row["text"] for row in conn.execute("SELECT * FROM pages WHERE document=?", (document,))}
        for row in report["results"]:
            location = row["location"]
            assert row["extraction_status"] == "trecho_original"
            assert row["quote"] == pages[location["page"]][location["start"]:location["end"]]
            if targets[row["quote"]] == "sustentada":
                assert row["verdict"] == "sustentada" and row["confidence"]["score"] is not None
                assert row["evidence"][0]["document"] == article_id and row["evidence"][0]["quote"] == source_text
            else:
                assert row["verdict"] == "sem atribuição" and not row["evidence"]
                assert row["complementary"][0]["document"] == article_id


def test_point_percentages_compare_decimal_formats_without_treating_qualified_numbers_as_exact():
    target = "A taxa do ensaio foi de 17,5%."
    assert comparison.point_rates(target, target, "The trial rate was 17.5%.") == ("17,5%", "17.5%", False)
    assert comparison.point_rates(target, target, "The trial rate was 11%.") == ("17,5%", "11%", True)
    assert comparison.point_rates(target, target, "The trial rate was up to 11%.") is None
    assert comparison.point_rates(target, target, "The trial rate was between 11% and 15%.") is None
    assert comparison.point_rates(target, target, "The trial rate was 11 to 15%.") is None
    assert comparison.scope_of({**DIRECT_SCOPE, "population": "incompatível"}) == "incompatível"


def test_comparable_named_trials_correct_a_mislabeled_numeric_conflict(monkeypatch):
    target = "No ensaio Farol de seis semanas, a acurácia dos adultos aumentou 21,5% em relação ao valor inicial."
    source = "In the Farol six-week trial, adult participants improved accuracy by 8.5% compared with baseline."
    mismatched = source.replace("adult participants", "children")
    assert comparison.trial_scope(target) == comparison.trial_scope(source)
    assert comparison.trial_scope(target) != comparison.trial_scope(mismatched)
    assert comparison.trial_scope(target) != comparison.trial_scope(source.replace("six-week", "two-week"))
    assert comparison.trial_scope(target) != comparison.trial_scope(source.replace("accuracy", "specificity"))

    def compare(project, run, name, instruction, payload, schema):
        wrong_population = "children" in payload["sources"][0]["text"]
        return {"verdict": "indeterminada", "rationale": "O modelo confundiu os valores com o escopo.",
                "recommendation": "", "needs_review": True, "issue_types": [], "missing_information": [],
                "evidence": [{"chunk_id": "1", "quote": payload["sources"][0]["text"]}],
                "scope_checks": {**(DIRECT_SCOPE if wrong_population else
                                    {"population": "parcial", "measure": "incompatível", "conditions": "incompatível"}),
                                 "result_form": "percentuais pontuais"}}

    monkeypatch.setattr(comparison, "cached_response", lambda *args: ("cache", None))
    monkeypatch.setattr(comparison, "save_response", lambda *args: None)
    monkeypatch.setattr(comparison, "call", compare)
    run = {"prompt": "fixture", "project": "project", "id": "run"}
    row = {"id": "chunk", "document": "article", "page": 1, "name": "Artigo", "printed": None, "start": 0,
           "section": "Resultados", "review": False, "text": source}
    result = comparison.compare_batch(run, target, [row], purpose="deep_analysis", target_excerpt=target)
    assert result["verdict"] == "contraditória" and result["scope_match"] == "direto"
    assert "21,5%" in result["rationale"] and "8.5%" in result["rationale"]
    uncertain = comparison.compare_batch(run, target, [{**row, "text": mismatched}],
                                         purpose="deep_analysis", target_excerpt=target)
    assert uncertain["verdict"] == "indeterminada" and uncertain["scope_match"] == "incompatível"
    matching_rate = source.replace("8.5%", "21.5%")
    supported = comparison.compare_batch(run, target, [{**row, "text": matching_rate}],
                                          purpose="deep_analysis", target_excerpt=target)
    assert supported["verdict"] == "sustentada" and supported["scope_match"] == "direto"


@pytest.mark.parametrize(("proposed", "scope_match", "expected", "calls"), [
    ("contraditória", "incompatível", "sem atribuição", 1),
    ("contraditória", "direto", "sem atribuição", 1),
    ("sustentada", "parcial", "parcial", 1),
    ("sustentada", "incerto", "sem atribuição", 1),
    ("não sustentada", "direto", "sem atribuição", 1),
])
def test_deep_verdict_checks_scope_and_citation_before_making_a_strong_claim(
    monkeypatch, proposed, scope_match, expected, calls,
):
    evidence = {"document": "article", "quote": EVIDENCE}
    row = {"id": "p1", "document": "article", "name": "Artigo", "format": "pdf", "page": 1, "start": 0,
           "end": len(EVIDENCE), "text": EVIDENCE, "review": False}
    evaluations = []

    def compare(run, target, rows, **options):
        evaluations.append(options)
        assert options["target_excerpt"] == CLAIM
        return {"verdict": proposed, "scope_match": scope_match, "evidence": [evidence], "rationale": "Base do ensaio.",
                "scope_checks": {"measure": "direto", "population": "direto", "conditions": "incerto"},
                "needs_review": False, "missing_information": []}

    monkeypatch.setattr(judgment, "retrieve", lambda *args, **kwargs: [row])
    monkeypatch.setattr(judgment, "compare_batch", compare)
    monkeypatch.setattr(judgment, "score_candidates", lambda *_: ("article", {}))
    run = {"project": "research", "corpus": [{"id": "article", "metadata": {}}], "bibliography": ""}
    result = deep_analysis.analyze_claim(run, {"claim": CLAIM, "quote": CLAIM, "citation": ""})
    assert result["verdict"] == expected
    assert len(evaluations) == calls
    if expected == "sem atribuição":
        assert result["confidence"]["score"] is None and result["needs_review"] and not result["evidence"]
    else:
        assert result["citation_origin"] == "inferida_rag" and result["needs_review"]
        assert result["scope_match"] == scope_match and result["evidence"] == [evidence]


def test_conflicting_readings_keep_both_evidence_quotes_without_a_conclusive_verdict(monkeypatch):
    texts = [EVIDENCE, "The volunteers achieved a 30% increase in accuracy during the trial."]
    evidence = [{"document": str(index), "quote": text} for index, text in enumerate(texts)]
    rows = [{**item, "id": item["document"], "name": "Artigo", "format": "pdf", "page": 1, "start": 0,
             "end": len(text), "text": text, "review": False} for item, text in zip(evidence, texts)]
    monkeypatch.setattr(deep_analysis, "retrieve", lambda *args, **kwargs: rows)

    def compare(run, target, candidates, *, second_reading, **options):
        if options.get("tiebreak"):
            return {"verdict": "indeterminada", "scope_match": "incerto", "evidence": [], "rationale": "Sem desempate seguro."}
        index = int(second_reading)
        return {"verdict": ("contraditória", "sustentada")[index], "scope_match": "direto",
                "evidence": [evidence[index]], "rationale": "Dados do ensaio.",
                "needs_review": False, "missing_information": []}

    monkeypatch.setattr(deep_analysis, "compare_batch", compare)
    run = {"project": "research", "corpus": [{"id": row["id"], "metadata": {"authors": ("Silva" if row["id"] == "0" else "Costa"), "year": 2020}} for row in rows], "bibliography": ""}
    result = deep_analysis.analyze_claim(run, {"claim": CLAIM, "quote": CLAIM, "citation": "(Silva, 2020; Costa, 2020)"})
    assert result["verdict"] == "indeterminada" and result["evidence"] == evidence
    assert "contraditória e sustentada" in result["rationale"] and result["confidence"]["score"] is None


def test_claim_is_not_declared_unsupported_when_expanded_search_finds_no_additional_passages(monkeypatch):
    evidence = {"document": "article", "quote": EVIDENCE}
    row = {"id": "p1", "document": "article", "name": "Artigo", "format": "pdf", "page": 1, "start": 0,
           "end": len(EVIDENCE), "text": EVIDENCE, "review": False}
    monkeypatch.setattr(deep_analysis, "retrieve", lambda *args, **kwargs: [row])

    def compare(run, target, rows, *, second_reading, **options):
        assert not second_reading
        return {"verdict": "não sustentada", "scope_match": "direto", "evidence": [evidence],
                "rationale": "A passagem não informa esse valor.", "needs_review": True, "missing_information": []}

    monkeypatch.setattr(deep_analysis, "compare_batch", compare)
    doi = "10.1234/cedrom"
    run = {"project": "research", "corpus": [{"id": "article", "metadata": {"doi": doi}}], "bibliography": ""}
    result = deep_analysis.analyze_claim(run, {"claim": CLAIM, "quote": CLAIM, "citation": doi})
    assert result["verdict"] == "indeterminada" and result["citation_status"] == "localizada"
    assert result["evidence"] == [evidence] and "não trouxe outros trechos" in result["rationale"]


def test_cited_methodological_limit_is_not_supported_after_two_readings(monkeypatch):
    doi = "10.1234/aurora"
    quote = "The observational protocol did not permit establishing a causal relationship."
    context = "The protocol recorded sleep changes in adults who took the supplement."
    rows = [{"id": str(index), "document": "article", "name": "Aurora", "format": "pdf", "page": index,
             "start": 0, "end": len(text), "text": text, "review": False}
            for index, text in enumerate((quote, context), 1)]
    evidence = {"document": "article", "quote": quote}
    reads = []

    def retrieve(project, query, documents, candidates, limit, **options):
        assert documents == ["article"]
        assert "observational design" in query
        return rows[:1] if candidates == 20 else rows

    def compare(run, target, supplied, *, second_reading, **options):
        assert supplied == (rows if second_reading else rows[:1])
        reads.append(second_reading)
        return {"verdict": "não sustentada", "scope_match": "direto", "evidence": [evidence],
                "rationale": "O desenho observacional não permite atribuir a melhora ao suplemento.",
                "needs_review": True, "missing_information": []}

    monkeypatch.setattr(deep_analysis, "retrieve", retrieve)
    monkeypatch.setattr(deep_analysis, "compare_batch", compare)
    run = {"project": "research", "corpus": [{"id": "article", "metadata": {"doi": doi}}], "bibliography": ""}
    claim = "O suplemento causou a melhora do sono no estudo Aurora."
    result = deep_analysis.analyze_claim(run, {"claim": claim, "quote": claim, "citation": doi})
    assert reads == [False, True]
    assert result["verdict"] == "não sustentada" and result["evidence"] == [evidence]
    assert result["citation_status"] == "localizada" and result["confidence"]["score"] is not None


def test_reported_subset_does_not_verify_every_age_group():
    target = "No protocolo Alvorada, a velocidade de leitura melhorou em todas as faixas etárias."
    source = ("The Alvorada protocol improved reading speed in adults. "
              "Reading speed outcomes in other age groups were not reported.")
    result = comparison.documented_limits(target, target, source, source)
    assert result["verdict"] == "parcial" and result["scope_match"] == "parcial"
    assert "adultos" in result["rationale"]
    children_only = target.replace("todas as faixas etárias", "crianças")
    assert comparison.documented_limits(children_only, children_only, source, source) == {}


def test_methodological_limit_must_be_literal_and_from_the_same_study():
    target = "O estudo Brisa mostrou que o suplemento causou melhora no sono dos adultos."
    proof = "The observational design cannot establish that the supplement caused better sleep scores."
    context = "The Brisa study observed improved sleep in adults who received the supplement. " + proof
    result = comparison.documented_limits(target, target, proof, context)
    assert result["verdict"] == "não sustentada" and result["explicit_limitation"]
    assert comparison.documented_limits(target, target, proof, context.replace("Brisa", "Nuvem")) == {}
    quote_without_limit = "The Brisa study observed improved sleep in adults who received the supplement."
    assert comparison.documented_limits(target, target, quote_without_limit, context) == {}
    row = {"id": "evidence", "text": context, "start": 0, "document": "article", "name": "Artigo", "page": 1,
           "printed": None, "section": "Resultados", "review": False}
    evidence = [{"quote": quote_without_limit}]
    contextual = comparison.include_documented_limit(target, target, evidence, row)
    assert contextual["verdict"] == "não sustentada"
    assert evidence[1]["quote"] == proof and context[evidence[1]["start"]:evidence[1]["end"]] == proof
    negated = target.replace("causou", "não causou")
    assert comparison.documented_limits(negated, negated, proof, context) == {}


def test_cited_causal_limit_is_classified_from_retrieved_text_without_another_model_call(monkeypatch):
    claim = "O estudo Brisa mostrou que o suplemento causou melhora no sono dos adultos."
    limitation = "The observational design cannot establish that the supplement caused better sleep scores."
    passage = "The Brisa study observed improved sleep in adults who received the supplement. " + limitation
    row = {"id": "methodology", "text": passage, "start": 0, "end": len(passage), "document": "article", "name": "Artigo",
           "format": "pdf", "page": 1, "printed": None, "section": "Metodologia", "review": False}
    doi = "10.1234/brisa"

    def search(project, query, documents, candidates, limit, **options):
        assert documents == ["article"] and "observational design" in query
        return [row]

    def should_not_call_model(*args, **options):
        pytest.fail("A limitação já foi identificada no texto original.")

    monkeypatch.setattr(deep_analysis, "retrieve", search)
    monkeypatch.setattr(deep_analysis, "compare_batch", should_not_call_model)
    run = {"project": "research", "corpus": [{"id": "article", "metadata": {"doi": doi}}], "bibliography": ""}
    result = deep_analysis.analyze_claim(run, {"claim": claim, "quote": claim, "citation": doi})
    evidence, = result["evidence"]
    assert result["verdict"] == "não sustentada" and result["citation_status"] == "localizada"
    assert evidence["quote"] == limitation and passage[evidence["start"]:evidence["end"]] == limitation
    assert "segunda leitura" not in " ".join(result["confidence"]["factors"])


def test_grounded_citations_infer_only_an_unambiguous_marker_in_the_scope():
    passage = "A estimativa foi divulgada no artigo de Silva et al. (10.1234/aurora)."
    assert audit.grounded_citation(passage, passage) == "10.1234/aurora"
    assert audit.grounded_citation(passage, "(10.1234/aurora)") == "(10.1234/aurora)"
    ambiguous = "Há dois estudos citados neste período (Silva, 2024) e (Costa, 2023)."
    assert audit.grounded_citation(ambiguous, "") == ""
    assert audit.grounded_citation(ambiguous, "(Costa, 2023)") == "(Costa, 2023)"


def test_empty_library_allows_local_style_without_model_or_consent(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Somente estilo"}).json()["id"]
        path = f"/projects/{project}/analysis"
        sample = "The groups were measured using the same sequence and the readings were registered for all participants. " * 12
        document = client.post(path + "/text", json={"name": "English sample", "text": sample}).json()["id"]
        assert worker.process_once()
        queued = client.post(path, json={"document": document, "material_kind": "article"})
        assert queued.status_code == 202 and worker.process_once()
        report = client.get(f"/audits/{queued.json()['id']}/results").json()
        assert report["status"] == "completed" and report["scope"]["language"] == "en"
        assert report["comparison"]["verdict"] == "indeterminada" and not report["articles"]
        assert report["style"]["results"][0]["score"] is not None
        assert report["usage"]["calls"] == 0


def test_sections_cover_disjoint_ranges_in_a_200_page_thesis(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with TestClient(api.app, headers=AUTH) as client:
        project = client.post("/projects", json={"name": "Seções do doutorado"}).json()["id"]
        path = f"/projects/{project}/analysis"
        with pymupdf.open() as pdf:
            for number in range(1, 201):
                page = pdf.new_page()
                if number != 3:
                    page.insert_text((44, 72), f"Página física {number} do material com texto suficiente para validação.")
            content = pdf.tobytes()
        uploaded = client.post(path + "/documents", files={"files": ("tese.pdf", content, "application/pdf")})
        assert uploaded.status_code == 202 and worker.process_once()
        doc = uploaded.json()["documents"][0]["id"]
        editor = f"{path}/documents/{doc}/sections"
        assert client.get(editor).json() == {"pages": 200, "sections": []}
        intro = {"id": "intro", "title": "Introdução", "pages": "1–2, 199-200"}
        assert client.put(editor, json={"sections": [intro, {"id": "x", "title": "Outra", "pages": "2-4"}]}).status_code == 422
        assert client.put(editor, json={"sections": [{**intro, "pages": "200-201"}]}).status_code == 422
        saved = client.put(editor, json={"sections": [intro, {"id": "development", "title": "Desenvolvimento", "pages": "3-198"}]})
        assert saved.is_success and client.get(editor).json() == saved.json()
        assert client.post(path, json={"document": doc, "section_id": "unsaved"}).status_code == 422
        request = {"document": doc, "section_id": "intro"}
        headers = {"Idempotency-Key": "section-run"}
        response = client.post(path, headers=headers, json=request)
        assert response.status_code == 202 and worker.process_once()
        ran = response.json()["id"]
        assert client.post(path, headers=headers, json=request).json()["id"] == ran
        assert client.put(editor, json={"sections": [{**intro, "pages": "1-2, 200"}]}).is_success
        assert client.post(path, headers=headers, json=request).status_code == 409
        report = client.get(f"/audits/{ran}/results").json()
        assert report["status"] == "completed" and report["pages_processed"] == report["pages_in_scope"] == 4
        assert {row["location"]["page"] for row in report["results"]} == {1, 2, 199, 200}
        assert {row["page"] for row in report["style"]["results"]} == {1, 2, 199, 200}
        assert report["scope"]["material_kind"] == "thesis" and report["scope"]["section"]["title"] == "Introdução"
        assert client.get(f"/projects/{project}/audits").json()[0]["scope"]["section"]["title"] == "Introdução"


def test_grouped_citation_compares_all_cited_articles(monkeypatch):
    # The numeric check would turn a 30%/7% "sustentada" into "parcial"; this test is about grouped citations.
    SAME_VALUE_EVIDENCE = EVIDENCE.replace("7%", "30%")
    searched = []
    row = {"id": "p1", "document": "a", "name": "Artigo", "format": "pdf", "page": 1, "start": 0,
           "end": len(SAME_VALUE_EVIDENCE), "text": SAME_VALUE_EVIDENCE, "review": False}

    def retrieve(project, query, ids, *args, **kwargs):
        searched.append(sorted(ids))
        return [row]

    monkeypatch.setattr(deep_analysis, "retrieve", retrieve)
    monkeypatch.setattr(deep_analysis, "compare_batch", lambda *args, **kwargs: {
        "verdict": "sustentada", "scope_match": "direto", "evidence": [{"document": "a", "quote": SAME_VALUE_EVIDENCE}],
        "rationale": "Base.", "needs_review": False, "missing_information": []})
    corpus = [{"id": "a", "metadata": {"title": "Estudo do sono", "authors": "Silva, J.", "year": "2020"}},
              {"id": "b", "metadata": {"title": "Outro", "authors": "Costa, A.", "year": "2019"}},
              {"id": "c", "metadata": {"title": "Terceiro", "authors": "Souza, M.", "year": "2018"}}]
    run = {"project": "p", "corpus": corpus, "bibliography": "SILVA, J. Estudo do sono. 2020.\nCOSTA, A. Outro. 2019."}
    result = deep_analysis.analyze_claim(run, {"claim": CLAIM, "quote": CLAIM, "citation": "(SILVA, 2020; COSTA, 2019)"})
    assert result["citation_status"] == "localizada" and result["verdict"] == "sustentada"
    assert searched[0] == ["a", "b"]


def test_tied_uncited_articles_are_read_together_and_only_confirmed_ones_are_attributed(monkeypatch):
    searched, compared = [], []
    rows = [{"id": f"p{d}", "document": d, "name": d, "format": "pdf", "page": 1, "start": 0,
             "end": len(EVIDENCE), "text": EVIDENCE, "review": False, "rerank_score": .91} for d in "dcbae"]

    def retrieve(project, query, ids, *args, **kwargs):
        searched.append(sorted(ids))
        return [row for row in rows if row["document"] in ids]

    def compare(run, target, passages, **kwargs):
        compared.append({row["document"] for row in passages})
        return {"verdict": "sustentada", "scope_match": "direto", "rationale": "Base.", "needs_review": False,
                "missing_information": [], "evidence": [{"document": "b", "quote": EVIDENCE}, {"document": "x", "quote": "?"}]}

    monkeypatch.setattr(judgment, "retrieve", retrieve)
    monkeypatch.setattr(judgment, "compare_batch", compare)
    run = {"project": "p", "corpus": [{"id": d, "metadata": {}} for d in "abcde"], "bibliography": ""}
    result = deep_analysis.analyze_claim(run, {"claim": CLAIM, "quote": CLAIM, "citation": ""})
    assert searched == [["a", "b", "c", "d", "e"]]
    assert result["attribution_score"]["margin"] == 0 and compared == [{"a", "b", "c"}]
    assert result["citation_origin"] == "inferida_rag" and result["citation_documents"] == ["b"]
    assert [item["document"] for item in result["evidence"]] == ["b"]


def test_uncited_claim_below_the_relevance_floor_is_not_judged(monkeypatch):
    rows = [{"id": "p1", "document": "a", "name": "a", "format": "pdf", "page": 1, "start": 0,
             "end": len(EVIDENCE), "text": EVIDENCE, "review": False, "rerank_score": -1.2}]
    monkeypatch.setattr(judgment, "retrieve", lambda *args, **kwargs: rows)
    monkeypatch.setattr(judgment, "compare_batch", lambda *args, **kwargs: pytest.fail("Passagem irrelevante não é julgada."))
    result = deep_analysis.analyze_claim({"project": "p", "corpus": [{"id": "a"}], "bibliography": ""},
                                         {"claim": CLAIM, "quote": CLAIM, "citation": ""})
    assert result["verdict"] == "sem atribuição" and result["attribution_score"]["candidates"] == []

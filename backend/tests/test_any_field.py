"""The product answers for any field: what the library covers, units of other areas and article suggestions."""
import pytest

from thesys import db as database, open_metadata, verification
from thesys.chat_answers import byline, local_answer
from thesys.chat_retrieval import intent_for
from thesys.judgment import library_match, no_reference
from thesys.numbers import compare


def ranking(score, method="reranker"):
    return {"method": method, "score": score, "minimum": .55}


def test_a_claim_says_whether_the_library_covers_its_subject():
    assert library_match(None) == library_match(ranking(None)) == library_match(ranking(-4.0)) == "fora da base"
    assert library_match(ranking(1.2)) == "relacionada"
    assert library_match(ranking(.3, "sobreposição lexical")) == "fora da base"
    finding = no_reference({"claim": "x"}, "motivo", [], ranking(2.0))
    assert finding["verdict"] == "sem atribuição" and finding["library_match"] == "relacionada"


@pytest.mark.parametrize("claim, source", [
    ("O concreto atingiu 45 MPa.", "The concrete reached 30 MPa."),
    ("A área plantada foi de 120 hectares.", "The planted area was 80 ha."),
    ("Foram avaliadas 40 escolas.", "We assessed 25 schools."),
    ("O custo foi de 300 reais.", "O custo foi de 150 reais."),
])
def test_units_of_other_fields_are_compared(claim, source):
    missing, conflicts = compare(claim, source)
    assert missing and conflicts
    assert compare(claim, claim) == ([], [])


def test_the_same_sample_under_another_name_is_not_a_conflict():
    assert compare("O estudo teve 120 alunos.", "The study had 120 participants.") == ([], [])


@pytest.mark.parametrize("question, intent", [
    ("Sugira artigos sobre erosão do solo", "listar_fontes"),
    ("Recomende estudos para sustentar esta afirmação", "listar_fontes"),
    ("Que artigos tratam de contratos administrativos?", "listar_fontes"),
    ("O que os estudos dizem sobre a proporção de idosos?", "explicar"),
    ("O que os indicadores mostram nos estudos?", "explicar"),
])
def test_requests_for_articles(question, intent):
    assert intent_for(question, False) == intent


def test_each_suggested_article_brings_its_reason():
    row = {"document": "d", "name": "a.pdf", "format": "pdf", "page": 3, "start": 0, "printed": None,
           "text": "A cobertura vegetal reduziu a erosão do solo em encostas."}
    catalogue = {"d": {"metadata": {"title": "Erosão em encostas", "authors": "Silva, A.; Souza, B.; Lima, C.", "year": 2020}}}
    text = local_answer("listar_fontes", {"1": row}, catalogue, "erosão do solo")["text"]
    assert "Erosão em encostas (Silva, A. et al., 2020)" in text and "«A cobertura vegetal reduziu" in text and "[1]" in text
    assert byline({"authors": None, "year": None}) == ""


REGISTERED = {"title": "Technology usage for teaching and learning in nursing education", "authors": "Gopolang Gause; Isaac Mokgaola",
              "year": 2022, "doi": "10.4102/curationis.v45i1.2261"}
PAGE = "Technology usage for teaching and\nlearning in nursing education\nGopolang Gause1\nhttps://doi.org/10.4102/\ncurationis.v45i1.2261"


def test_the_registry_replaces_a_wrong_byline_of_the_same_work(monkeypatch):
    monkeypatch.setenv("OPEN_METADATA", "1")
    asked = []
    monkeypatch.setattr(open_metadata, "fetch", lambda doi=None, title=None: asked.append(doi) or (REGISTERED, "openalex"))
    wrong = {"title": REGISTERED["title"], "authors": "Creative Commons", "year": 2021, "doi": None}
    found = open_metadata.complete(wrong, PAGE)
    assert asked == ["10.4102/curationis.v45i1.2261"]
    assert found["authors"].startswith("Gopolang Gause") and found["year"] == 2021
    assert open_metadata.complete({**wrong, "edited": ["authors"]}, PAGE)["authors"] == "Creative Commons"


def test_the_registry_of_a_discussed_or_unprinted_work_is_refused(monkeypatch):
    monkeypatch.setenv("OPEN_METADATA", "1")
    monkeypatch.setattr(open_metadata, "fetch", lambda doi=None, title=None: (REGISTERED, "openalex") if doi else (None, None))
    letter = {"title": "Infection of wild animals in a reserve", "authors": "Michele Miller; Tanya Kerr", "year": 2021,
              "doi": "10.1/cited"}
    kept = open_metadata.complete(letter, letter["title"] + "\nMichele Miller\n" + "text " * 600 + PAGE)
    assert kept["authors"] == letter["authors"] and "registry" not in kept
    assert "registry" not in open_metadata.complete({"title": "Science of the Total Environment", "authors": "", "doi": "10.1/x"},
                                                   "Science of the Total Environment\nMario Coccia")


def test_a_study_group_does_not_lead_the_byline():
    assert open_metadata.people_first("on behalf of the Study Group; Paul McKeigue") == "Paul McKeigue; on behalf of the Study Group"


def test_a_sentence_copied_from_the_source_is_decided_by_its_text(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATA", tmp_path)
    database.initialize()
    page = ("Introduction. To validate these markers, we performed a multicenter study including 318 patients with breast "
            "carci-\nnomas from four hospitals. The end.")
    with database.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name) VALUES ('p','o','n')")
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status) VALUES ('d','p','article','pdf','a.pdf','s','ready')")
        conn.execute("INSERT INTO pages VALUES ('d',1,?,NULL,0)", (page,))
        conn.execute("INSERT INTO chunks VALUES ('c','d',1,'',0,?,?)", (len(page), page))
    sentence = ("To validate these markers, we performed a multicenter study including {} patients with breast carcinomas "
                "from four hospitals (Silva, 2020).")

    def judge(text, documents=("d",)):
        return verification.copied_sentence("p", text, list(documents), "(Silva, 2020)")

    assert judge(sentence.format(318))["verdict"] == "sustentada"
    changed = judge(sentence.format(191))
    assert changed["verdict"] == "contraditória" and "191" in changed["rationale"] and "318" in changed["rationale"]
    assert changed["evidence"][0]["quote"] in page
    assert judge(sentence.format(318).replace("we performed", "we avoided")) is None
    assert judge(sentence.format(318), ()) is None and judge("Too short 318 patients.") is None


def test_the_title_at_the_top_of_the_page_identifies_the_work(monkeypatch):
    monkeypatch.setenv("OPEN_METADATA", "1")
    monkeypatch.setattr(open_metadata, "fetch", lambda doi=None, title=None: (REGISTERED, "openalex") if doi else (None, None))
    found = open_metadata.complete({"title": "Curationis Curationis", "authors": "Daniel Silbergeld", "doi": "10.1/x"}, PAGE)
    assert found["authors"].startswith("Gopolang Gause") and found["title"] == REGISTERED["title"]


def test_a_changed_name_is_a_contradiction_only_when_the_source_never_uses_it(monkeypatch):
    assert verification.designators("O 5TSTS, a IGF-1 e 12 idosos em 2019 (p = 0,05)") == {
        ("", "tsts"): {"5": "5TSTS"}, ("igf", ""): {"1": "IGF-1"}}
    database.initialize()
    with database.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name) VALUES ('pn','o','n')")
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status,metadata) VALUES "
                     "('dn','pn','article','pdf','a.pdf','sn','ready','{}')")
        conn.execute("INSERT INTO pages(document,number,text,review) VALUES ('dn',1,'New experiments on TREM-1 and IGF-1, IGF-2.',0)")
    monkeypatch.setattr(verification.nli, "enabled", lambda: True)
    monkeypatch.setattr(verification.nli, "classify", lambda pairs: [(.97, .02, .01)] * len(pairs))
    item = {"document": "dn", "quote": "New experiments should investigate TREM-1 and IGF-1."}
    found = verification.changed_designator({"quote": "É preciso investigar o TREM-2."}, {"evidence": [item]}, ["dn"])
    assert found["verdict"] == "contraditória" and "TREM-1" in found["rationale"]
    assert verification.changed_designator({"quote": "É preciso investigar a IGF-2."}, {"evidence": [item]}, ["dn"]) is None
    assert verification.changed_designator({"quote": "É preciso investigar o TREM-1."}, {"evidence": [item]}, ["dn"]) is None


def test_of_two_works_of_the_same_year_the_one_that_supports_the_sentence_is_chosen(monkeypatch):
    from thesys import judgment
    verdicts = {}
    monkeypatch.setattr(judgment, "evaluate", lambda run, claim, query, ids: (
        ({"verdict": verdicts[ids[0]]}, None, None) if verdicts[ids[0]] else (None, None, ("sem trechos", "x"))))
    choose = lambda **given: (verdicts.clear(), verdicts.update(given), judgment.disambiguate({}, {}, "q", list(given)))[2]
    assert choose(a="sustentada", b="parcial")[0] == "a"
    assert choose(a=None, b="contraditória")[0] == "b"
    assert choose(a="sustentada", b="sustentada") is None
    assert choose(a="sustentada", b="contraditória") is None
    assert choose(a="fora do escopo da fonte", b="indeterminada") is None

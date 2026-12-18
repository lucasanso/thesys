from thesys import case_metrics as m


def case(label, verdict, doc="a", docs=("a",), citing="c1", **extra):
    return {"label": label, "verdict": verdict, "doc": doc, "docs": list(docs), "citing": citing, "claim": label + verdict,
            **extra}


def test_correct_requires_the_right_article_for_cited_labels():
    assert m.correct(case("sustentada", "parcial"))
    assert not m.correct(case("sustentada", "sustentada", docs=("b",)))
    assert m.correct(case("contraditória", "contraditória"))
    assert not m.correct(case("contraditória", "indeterminada"))
    assert m.correct(case("sem referência", "sem atribuição", docs=()))
    assert m.correct(case("sem referência", "sustentada"))
    assert m.correct(case("fonte não disponível", "fonte não disponível", doc=None, docs=()))


def test_legacy_kinds_keep_their_meaning():
    assert m.correct({"kind": "sem_fonte", "verdict": "sem atribuição", "docs": [], "claim": "x"})
    assert not m.correct({"kind": "sem_fonte", "verdict": "sustentada", "docs": ["a"], "claim": "x"})


def test_split_is_by_source_document_never_by_index():
    cases = [{"doc": f"d{i // 3}", "claim": str(i)} for i in range(300)]
    sides = {}
    for item in cases:
        sides.setdefault(item["doc"], set()).add(m.split_side(item))
    assert all(len(value) == 1 for value in sides.values())
    share = sum(m.split_side(c) == "validacao" for c in cases) / len(cases)
    assert .2 < share < .5


def test_summary_interval_and_reproducibility():
    run = [case("sustentada", "sustentada", citing=f"c{i}", id=str(i)) for i in range(30)] + \
          [case("contraditória", "contraditória", citing=f"k{i}", id=f"k{i}") for i in range(10)]
    result = m.report([run, run])
    assert result["metricas"]["acerto"]["valor"] == 1
    assert result["metricas"]["acerto"]["ic95"] == [1, 1]
    assert result["metricas"]["reprodutibilidade"]["valor"] == 1
    assert result["metricas"]["macro_f1"]["valor"] == 1


def test_calibration_error():
    cases = [case("sustentada", "sustentada", confidence=.9) for _ in range(9)] + \
            [case("sustentada", "contraditória", confidence=.9)]
    assert abs(m.ece(cases)) < 1e-9
    assert m.ece([case("sustentada", "contraditória", confidence=.95)]) > .9


def test_a_perfect_system_reaches_macro_f1_of_one():
    """The right source for an uncited claim and "sem atribuição" for a claim without source are right answers."""
    run = [case("sustentada", "sustentada"), case("sem referência", "sustentada"),
           case("sem referência", "sem atribuição", docs=()), case("sem fonte", "sem atribuição", doc=None, docs=())]
    assert m.macro_f1(run) == 1
    assert m.macro_f1([*run, case("contraditória", "sustentada")]) < 1

"""Compare the quantities in a claim with those in its evidence, without a model.

"12%", "12 %", "12 por cento" and "0,12" are the same proportion; "3,5" and "3.5" the same decimal. A claim that
reports 12% against evidence that reports 21% for the same unit is a divergence worth flagging even when the
language model calls the claim supported.
"""
import re
from difflib import SequenceMatcher

from .citations import MARKER_SEPARATOR
from .segmentation import sentence_ends

WORD_PERCENT = re.compile(r"\bpor\s*cento\b|\bpercent\b", re.I)
QUANTITY = re.compile(
    r"(?<![\w.,])([+-−]?\d{1,3}(?:[.,\s]\d{3})+(?:[.,]\d+)?|[+-−]?\d+(?:[.,]\d+)?)(?:st|nd|rd|th|º|ª)?\s*"
    r"(%|‰|mg/kg|mg/dl|kg/m²|kg/m2|mg|kg|g|µg|mcg|ml|mL|l|mm|cm|m|km|°c|ºc|h|min|anos|years|dias|days|meses|months|semanas|weeks|"
    r"pacientes|patients|inpatients|participantes|participants|indivíduos|individuals|idosos|elderly|"
    r"estudos|studies|artigos|articles|grupos?|groups?|modelos?(?:\s+estatísticos?)?|(?:statistical\s+)?models?|vezes|times|pontos?|points?|"
    r"ano|year|day|dia|month|mês|week|semana|nm|kg/m\^2|m/s|cm²|cm2|mmhg|kcal|hz|"
    # Other fields: money, land, energy, mechanics and the people or bodies counted by education, law and economics.
    r"reais|dólares|dollars|euros?|hectares?|ha|kg/ha|t/ha|toneladas?|tonnes?|mpa|gpa|kpa|kwh|mwh|kw|mw|kn|m³|m3|km²|km2|"
    r"habitantes|inhabitants|alunos|estudantes|students|pupils|professores|teachers|escolas|schools|"
    r"empresas|companies|firms|municípios|municipalities|famílias|families|domicílios|households|"
    r"processos\s+judiciais|lawsuits|amostras|samples|entrevistas|interviews)?(?![\w])", re.I)
# A number without a unit takes the statistic written just before it as its unit: "OR 0,58 (IC95% 0,45−0,75)",
# "hazard ratios de 0,64", "[IC] de 95% 0,41–3,92", "p menores que 0,03". Without it, odds ratios, intervals and p
# values were never compared (docs 4.2.2).
STATISTICS = {"or": "or", "odds ratio": "or", "odds ratios": "or", "razão de chances": "or", "razões de chances": "or",
              "hr": "hr", "hazard ratio": "hr", "hazard ratios": "hr", "razão de risco": "hr", "razões de risco": "hr",
              "rr": "rr", "risk ratio": "rr", "risco relativo": "rr", "irr": "rr", "aor": "or", "ahr": "hr",
              "ic": "ic", "ci": "ic", "intervalo de confiança": "ic", "confidence interval": "ic", "p": "p", "r": "r",
              "n": "n", "ρ": "r", "β": "β", "percentil": "percentil", "percentile": "percentil",
              "cluster": "cluster", "grupo": "grupo_id", "group": "grupo_id", "modelo": "modelo_id", "model": "modelo_id",
              "nível de significância": "p", "significance level": "p", "α": "p", "alfa": "p"}
LABEL = re.compile(
    r"(?:^|[^\w])(" + "|".join(sorted(map(re.escape, STATISTICS), key=len, reverse=True)) + r")\]?\s*"
    r"(?:\[?(?:ic|ci|hr|or|rr)\]?\s*)?(?:(?:de|of)\s+)?(?:95\s*%\s*)?(?:\[?(?:ic|ci)\]?\s*)?"
    r"(?:[=¼<>≤≥:,]|menor(?:es)?\s+que|maior(?:es)?\s+que|inferior(?:es)?\s+a|superior(?:es)?\s+a|(?:de|of)(?=\s))?\s*"
    r"(?:[+-−]?\d+(?:[.,]\d+)?\s*(?:[-–−]|to|a|e|and)\s*)?$", re.I)
CITATION_YEAR = re.compile(r"^(?:19|20)\d{2}$")
UNITS = {"kg/m2": "kg/m²", "ºc": "°c", "mcg": "µg", "ml": "ml", "years": "anos", "days": "dias", "months": "meses", "weeks": "semanas",
         "patients": "pacientes", "participants": "participantes", "individuals": "indivíduos", "studies": "estudos",
         "articles": "artigos", "inpatients": "pacientes", "elderly": "idosos",
         "year": "anos", "ano": "anos", "day": "dias", "dia": "dias", "month": "meses", "mês": "meses",
         "week": "semanas", "semana": "semanas", "groups": "grupos", "group": "grupos", "grupo": "grupos",
         "models": "modelos", "model": "modelos", "modelo": "modelos", "times": "vezes", "point": "pontos",
         "points": "pontos", "ponto": "pontos", "kg/m^2": "kg/m²", "cm2": "cm²",
         "dollars": "dólares", "euro": "euros", "hectare": "ha", "hectares": "ha", "tonelada": "toneladas",
         "tonne": "toneladas", "tonnes": "toneladas", "m3": "m³", "km2": "km²", "inhabitants": "habitantes",
         "estudantes": "alunos", "students": "alunos", "pupils": "alunos", "teachers": "professores",
         "schools": "escolas", "companies": "empresas", "firms": "empresas", "municipalities": "municípios",
         "families": "famílias", "households": "domicílios", "lawsuits": "processos judiciais",
         "samples": "amostras", "interviews": "entrevistas"}
# Different words for the people of one sample ("120 alunos" against "120 participants"): the same count matches.
PEOPLE = {"pacientes", "participantes", "indivíduos", "idosos", "alunos", "professores"}
PERIOD = re.compile(r"^[-‑–](year|month|day|week)s?\b", re.I)
AGE = re.compile(r"\b(?:age[d]?|idade de|idades entre)\s*$", re.I)
AGE_RANGE = re.compile(r"\s*(?:a|e|to|and|[-–])\s*\d+\s*(?:anos|years)\b", re.I)


def readings(raw):
    """Possible numeric values of a written number: "1.200" may be 1200 (pt) or 1.2 (en)."""
    raw = raw.replace("−", "-").replace(" ", "")
    values = set()
    if re.fullmatch(r"[+-]?\d+", raw):
        return {float(raw)}
    for thousands, decimal in ((".", ","), (",", ".")):
        text = raw.replace(thousands, "") if raw.count(thousands) and (raw.count(decimal) or re.search(
            r"\d[" + re.escape(thousands) + r"]\d{3}(?:\D|$)", raw)) else raw
        try:
            values.add(float(text.replace(decimal, ".")))
        except ValueError:
            pass
    return values


def quantities(text, *, skip=""):
    """Extract (values, unit) pairs, ignoring citation years and reference markers."""
    if skip:
        for marker in skip.split(MARKER_SEPARATOR):
            text = text.replace(marker, " ")
    text = WORD_PERCENT.sub("%", text)
    text = re.sub(r"\[[\d,;\s\-–]+\]", " ", text)
    found = []
    for match in QUANTITY.finditer(text):
        number, unit = match[1], (match[2] or "").casefold()
        if CITATION_YEAR.match(number) and not unit:
            continue
        values = readings(number)
        if not values:
            continue
        unit = UNITS.get(unit, unit)
        if unit.startswith(("statistical ", "modelo ", "modelos ")):
            unit = "modelos"
        if not unit:
            before = text[max(0, match.start() - 48):match.start()]
            label = LABEL.search(before)
            if label:
                unit = STATISTICS.get(label[1].casefold(), label[1].casefold())
            elif period := PERIOD.match(text[match.end():]):
                unit = UNITS[period[1].casefold()]
            elif AGE.search(before) or AGE_RANGE.match(text[match.end():]):
                unit = "anos"
            elif re.match(r"\s*(?:th|st|nd|rd)?\s*(?:percentil|percentile)", text[match.end():match.end() + 16], re.I):
                unit = "percentil"
        if unit == "%":
            # A proportion may be written as a fraction in the source.
            values |= {round(value / 100, 6) for value in values}
        found.append((frozenset(round(value, 6) for value in values), unit, match[0].strip()))
    return found


def same(left, right):
    return any(abs(a - b) <= max(1e-6, 0.005 * max(abs(a), abs(b))) for a in left for b in right)


def equivalent(left, right):
    """A coincidental age/sample size must not mask a different percentage or statistic."""
    values, unit, written = left
    other, other_unit, other_written = right
    if unit == other_unit == "%":
        return same(readings(written.rstrip(" %")), readings(other_written.rstrip(" %")))
    if unit and other_unit and unit != other_unit and not {unit, other_unit} <= PEOPLE:
        return False
    if "%" in {unit, other_unit}:
        fraction = other if unit == "%" else values
        percentage = written if unit == "%" else other_written
        return same({value / 100 for value in readings(percentage.rstrip(" %"))},
                    {value for value in fraction if 0 <= value <= 1})
    return same(values, other)


SCOPE_AXES = (
    (r"homens|masculino[s]?|men|males?", r"mulheres|feminino[s]?|women|females?"),
    (r"idos[oa]s?|elderly|older adults?", r"crianças?|children|child|jovens|young adults?"),
    (r"brasil|brazil|brasileir[oa]s?|brazilians?", r"mundial|global|worldwide|world"),
    (r"controle|control|placebo", r"intervenção|intervention|treatment|tratamento"),
    (r"baseline|inicial|antes|before", r"follow[- ]up|seguimento|após|after"),
    (r"prevalência|prevalence", r"incidência|incidence", r"mortalidade|mortality"),
)
SCOPE_PATTERNS = tuple(tuple(re.compile(r"\b(?:" + pattern + r")\b", re.I) for pattern in axis)
                       for axis in SCOPE_AXES)


def different_scope(claim, evidence):
    """Conservative veto when two passages explicitly describe different groups or outcomes."""
    for axis in SCOPE_PATTERNS:
        left = {pattern for pattern in axis if pattern.search(claim)}
        if left:
            right = {pattern for pattern in axis if pattern.search(evidence)}
            if right and left.isdisjoint(right):
                return True
    return False


def compare(claim_text, evidence_text, *, citation=""):
    """Return (missing, conflicts): claim quantities absent from the evidence, and those whose unit appears in the
    evidence only with other values."""
    claimed = quantities(claim_text, skip=citation)
    reported = quantities(evidence_text)
    missing, conflicts = [], []
    # Numbers the quoted passage shares with the claim show that both report the same result; a number left over on
    # each side, of the same kind, is then a changed value even without a unit ("HR de 0,64 e 1,42" against
    # "HR of 1.61 and 1.42").
    aligned = any(any(equivalent(item, other) for other in reported) for item in claimed
                  if not (item[1] == "%" and item[0] & {95., .95}))
    unpaired = list(reported)
    for item in claimed:
        match = next((other for other in unpaired if equivalent(item, other)), None)
        if match is not None:
            unpaired.remove(match)
    comparable = not different_scope(claim_text, evidence_text)
    for item in claimed:
        _, unit, written = item
        if any(equivalent(item, other) for other in reported):
            continue
        missing.append(written)
        if not comparable:
            continue
        alternatives = [text for _, other_unit, text in unpaired if unit and other_unit == unit]
        if aligned and not alternatives and unit in {"%", "ic", "or", "hr", "rr", "anos"}:
            # Tables and ranges often print the unit only on one endpoint.
            candidates = [text for _, other_unit, text in unpaired if not other_unit and kind(text) == kind(written)]
            if len(candidates) == 1:
                alternatives = candidates
        if not alternatives and aligned:
            alternatives = [text for _, other_unit, text in unpaired
                            if other_unit == unit and kind(text) == kind(written)]
            if len(alternatives) != 1:
                continue
        if alternatives:
            conflicts.append({"thesis": written, "source": sorted(set(alternatives))[:3]})
    return missing, conflicts


# Digits glued to a letter belong to a name ("IGF1", "CD8"); "MCP-1" and "IL-10" keep theirs, set off by the hyphen.
WRITTEN = re.compile(r"(?<![^\W_])(?:\d{1,3}(?:[.,\s]\d{3})+(?:[.,]\d+)?(?!\d)|\d+(?:[.,·]\d+)?)")


def written_numbers(text, skip=""):
    for marker in filter(None, skip.split(MARKER_SEPARATOR)):
        text = text.replace(marker, " ")
    text = re.sub(r"\[[\d,;\s\-–]+\]", " ", text)
    return [(readings(re.sub(r"\s", "", match[0]).replace("·", ".")), match[0]) for match in WRITTEN.finditer(text)]


def swapped_value(claim_text, evidence_text, *, citation=""):
    """The one number that differs between a claim and a source sentence with the same numbers in the same order.

    Units are not needed: the numbers around it show that both sentences report the same thing ("modelos 1 e 1"
    against "modelos 1 e 2", "IL-4 e IL-4" against "IL-4 and IL-10"). Returns a conflict or None.
    """
    claimed = written_numbers(claim_text, citation)
    if len(claimed) < 2 or different_scope(claim_text, evidence_text):
        return None
    evidence = " ".join(re.sub(r"(?<=[^\W\d_])-\s*\n\s*(?=[^\W\d_])", "", evidence_text).split())
    cuts = sorted({0, *sentence_ends(evidence), len(evidence)})
    for sentence in [evidence, *(evidence[a:b] for a, b in zip(cuts, cuts[1:]))]:
        reported = written_numbers(sentence)
        if len(reported) != len(claimed):
            continue
        known = []

        def identify(values):
            for index, other in enumerate(known):
                if same(values, other):
                    return index
            known.append(values)
            return len(known) - 1

        left, right = ([identify(values) for values, _ in side] for side in (claimed, reported))
        changes = [change for change in SequenceMatcher(None, left, right, False).get_opcodes() if change[0] != "equal"]
        if len(changes) == 1:
            tag, start, stop, other, end = changes[0]
            if tag == "replace" and stop - start == end - other == 1:
                return {"thesis": claimed[start][1], "source": [reported[other][1]]}
    return None


def kind(written):
    """Integer or decimal, as written: "264" and "132" are of one kind, "0,64" and "1.61" of another."""
    number = re.match(r"[+-−]?[\d.,\s]+", written)
    text = number[0].strip() if number else written
    return "decimal" if re.search(r"^[+-−]?0[.,]|[.,]\d{1,2}$|[.,]\d{4,}$", text) else "integer"

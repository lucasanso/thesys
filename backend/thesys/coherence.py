"""R-50: a result the thesis reports with different numbers in two places (resumo × resultados, capítulo × conclusão).

Two sentences describe the same result when, apart from the numbers, they use nearly the same words. They are in
conflict when one of them gives a value the other does not have for the same unit or statistic, and either they
share another number (the same sample, the same year) or their wording is almost identical. Sentences that differ by
a word that names another group or moment ("homens" × "mulheres", "inicial" × "final") describe two results, not one.

No model and no LLM: the check reuses numbers.quantities and the search terms, and runs on the whole thesis.
"""
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations

from .numbers import kind, quantities, same
from .retrieval import bibliography_boundary, search_terms

SENTENCE = re.compile(r"(?<=[.!?;])\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ(\[])")
CONTRAST = set("""
homens mulheres masculino feminino masculinos femininos sexo idade jovens adultos idosos criancas adolescentes
grupo grupos controle controles intervencao intervencoes experimental placebo caso casos
inicial iniciais final finais antes depois basal baseline seguimento pre pos primeiro segundo terceiro
urbano rural comunidade institucionalizados hospitalizados ambulatorial
men women male female males females young older children control intervention before after follow
first second third urban rural community hospital
""".split())
YEAR = re.compile(r"^(?:19|20)\d\d$")
# Section labels that open a sentence in abstracts ("Resultados: ...") say nothing about the result itself.
LABELS = set("""resumo abstract objetivo objetivos objective objectives metodo metodos methods method resultados results
conclusao conclusoes conclusion conclusions introducao introduction background discussao discussion""".split())
MAX_SHARED = 200  # a term in more sentences than this does not pick candidate pairs
# A reference entry, a running header or a table of contents line: volume, issue and pages, a DOI or a link.
REFERENCE = re.compile(r"(?i)\b(?:v\.|vol\.|n\.|p\.|pp\.)\s*\d|\d+\s*\(\d+\)\s*:\s*\d|doi|https?://|www\.|"
                       r"\b10\.\d{4,9}/|(?:19|20)\d\d\s*;\s*\d+\s*(?:\(\d+\))?\s*:\s*\d|creative commons?|licensed under|"
                       r"\[internet\]|acesso em|accessed|\bet al\.?,?\s*(?:19|20)\d\d\b|\.{4,}")


def sentences(parts):
    """(location, sentence) for every sentence with a number, up to the reference list; parts are
    {"location", "text"} in reading order."""
    for part in parts:
        text = part.get("text") or ""
        boundary = bibliography_boundary(text)
        if boundary:
            text = text[:boundary.start()]
        for sentence in SENTENCE.split(" ".join(text.split())):
            tokens = sentence.split()
            numbers = sum(bool(re.search(r"\d", token)) for token in tokens)
            # A table row or a list of values: more than a quarter of the tokens are numbers.
            if numbers and 6 <= len(tokens) <= 120 and numbers <= len(tokens) / 4 and not REFERENCE.search(sentence):
                yield part.get("location"), sentence
        if boundary:
            return


def words(text):
    return {term for term in search_terms(re.sub(r"\d+(?:[.,]\d+)?", " ", text)) if len(term) >= 4} - LABELS


def incidental(unit, written):
    """A year or a small label number ("Modelo 2", "Tabela 3") is not a result."""
    return not unit and (YEAR.match(written) or re.fullmatch(r"\d", written))


def conflict(left, right, *, loose=False):
    """The values of left that right reports otherwise, or [] when they agree or describe different results.
    loose lowers the wording thresholds: more candidates, for a reading that confirms them (find(confirm=...))."""
    floor, close = (.35, .45) if loose else (.5, .6)
    (left_words, left_values), (right_words, right_values) = left, right
    union = left_words | right_words
    if not union:
        return []
    overlap = len(left_words & right_words) / len(union)
    # Each side names a group or a moment the other does not ("homens" × "mulheres"): two results, not one.
    if overlap < floor or ((left_words - right_words) & CONTRAST and (right_words - left_words) & CONTRAST):
        return []
    left_values = [value for value in left_values if not incidental(value[1], value[2])]
    right_values = [value for value in right_values if not incidental(value[1], value[2])]
    shared = any(same(a, b) for a, _, _ in left_values for b, _, _ in right_values)
    found = []
    for values, unit, written in left_values:
        if any(same(values, other) for other, _, _ in right_values):
            continue
        # Without a shared number to show both report the same result, a unit and close wording must.
        if not shared and (overlap < close or not unit):
            continue
        others = [text for other, other_unit, text in right_values
                  if other_unit == unit and kind(text) == kind(written)
                  and not any(same(other, mine) for mine, _, _ in left_values)]
        if others:
            found.append({"value": written, "other": sorted(set(others))[:3]})
    return found


def find(parts, *, same_location=False, confirm=None):
    """Pairs of sentences that report the same result with different values.

    confirm(first, second, values) -> bool, when given, reads each candidate found with the loose thresholds and keeps
    only those it confirms (two sentences with the same words may still describe two results)."""
    items = [(location, text, words(text), quantities(text)) for location, text in sentences(parts)]
    items = [item for item in items if item[3] and item[2]]
    # A running header or footer repeats on many pages with only the page number changing.
    pages = defaultdict(set)
    for location, text, _, _ in items:
        pages[re.sub(r"\d+", "#", text)].add(location)
    items = [item for item in items if len(pages[re.sub(r"\d+", "#", item[1])]) < 3]
    by_term = defaultdict(list)
    for index, item in enumerate(items):
        for term in item[2]:
            by_term[term].append(index)
    candidates = set()
    for indexes in by_term.values():
        if len(indexes) <= MAX_SHARED:
            candidates.update(combinations(indexes, 2))
    found = []
    for first, second in sorted(candidates):
        a, b = items[first], items[second]
        if a[1] == b[1] or (a[0] == b[0] and not same_location):
            continue
        values = conflict((a[2], a[3]), (b[2], b[3]), loose=confirm is not None)
        if values:
            found.append((a, b, values))
    if confirm is not None and found:
        with ThreadPoolExecutor(min(8, len(found))) as pool:
            kept = list(pool.map(lambda item: confirm(item[0][1], item[1][1], item[2]), found))
        found = [item for item, keep in zip(found, kept) if keep]
    return [{"first": {"location": a[0], "text": a[1]}, "second": {"location": b[0], "text": b[1]}, "values": values}
            for a, b, values in found]


VERSION = "coherence-3"
# The divergence is the rule's: asked both, the model took different values as a sign of different results
# (204 of 391 answers), so it is asked only whether the two passages measure the same thing, and the divergent
# values are hidden from it: told to ignore them, it still did.
INSTRUCTION = ("Você recebe dois trechos do mesmo texto acadêmico; alguns valores foram ocultados como [VALOR]. "
               "Responda em JSON. mesma_medida: true se os dois trechos descrevem a mesma "
               "medida ou o mesmo resultado (mesma variável, população, grupo, momento e critério), de modo que "
               "deveriam informar o mesmo valor; false se descrevem medidas diferentes (outro grupo, sexo, faixa "
               "etária, critério, modelo, tabela, desfecho ou momento). motivo: uma frase em português.")


def reader(run):
    """confirm() for find(): the cheap model (O-06) reads each candidate pair; answers are cached by content."""
    from .llm import BOOLEAN, STRING, cached_response, call, object_schema, save_response

    schema = object_schema(mesma_medida=BOOLEAN, motivo=STRING)

    def hidden(text, written):
        for value in sorted(set(written), key=len, reverse=True):
            text = re.sub(r"(?<![\w.,])" + re.escape(value) + r"(?![\w])", "[VALOR]", text)
        return text

    def confirm(first, second, values):
        payload = {"trecho_1": hidden(first, [item["value"] for item in values]),
                   "trecho_2": hidden(second, [other for item in values for other in item["other"]])}
        key, cached = cached_response(run["project"], "coherence_first", VERSION, payload)
        answer = cached if cached is not None else call(run["project"], run["id"], "coherence_first", INSTRUCTION,
                                                        payload, schema)
        if cached is None:
            save_response(run["project"], key, answer)
        return answer.get("mesma_medida") is True
    return confirm

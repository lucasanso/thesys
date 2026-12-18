"""Two things the readings could not settle: a finding extended beyond the source, and text pasted from a PDF.

- The text takes a finding of the source and extends it to more people, places or objects. The source confirms the
  finding and says nothing of the extension, which is partial support. The readings split over these claims between
  doubt, another subject and partial, because they judged the sentence as one block.
- A sentence copied from a PDF brings the line number of the page into the middle of it, and the readings looked for
  that number in the source.
"""
import re

from pydantic import ValidationError

from . import nli
from .comparison import cited_quote
from .db import db, dump
from .evidence import Quote, literal_evidence
from .llm import STRING, InvalidJSON, Refused, Truncated, cached_response, call, object_schema, save_response
from .retrieval import readable

REVISION = "extension-3"
CONFIRMED = .5
# Wording that takes a finding beyond the cases studied.
WIDENING = re.compile(
    r"(?i)\b(?:n[ãa]o (?:apenas|somente|(?:se|deve\w*|pode\w*|est\w+|\w+ se)(?: \w+){0,2} (?:restring|restrit|limit)\w*|"
    r"(?:se )?(?:restring|limit)\w+)|extrapol\w+|estend\w+|generaliz\w+|independentemente d\w+|(?:em|a) qua(?:lquer|isquer)|"
    r"mais ampl\w+|(?:can|could|may|might) be (?:extended|generali[sz]ed|extrapolated)|regardless of|"
    r"not (?:limited|restricted) to)\b")
WIDENS = "estende"
RELATIONS = (WIDENS, "repete", "contraria", "afirma causa", "outro assunto")
INSTRUCTION = (
    "Uma frase de tese pode partir de um resultado da fonte e estendê-lo a mais pessoas, lugares, condições, métodos ou "
    "objetos do que a fonte estudou. Decida se material faz isso, nesta ordem. "
    "1. Em quote, copie de sources, sem traduzir, a frase literal com o resultado, o método ou a ideia mais próxima do que "
    "material toma como ponto de partida, com seu chunk_id. Prefira a frase que se entende sozinha. "
    "2. Em finding, diga em português, em uma frase curta, só o que a frase de quote afirma. Não acrescente população, "
    "local, números nem condições que estejam em outras partes de sources e não em quote. "
    "3. Em extension, escreva para o que material estende esse resultado além do que sources estudou. Deixe vazio se "
    "material não estende nada. "
    "4. Em relation, classifique o que material faz com esse resultado. estende: trata do mesmo fenômeno, relação, método, "
    "medida ou recomendação e o aplica a outros casos, ou diz que ele vale ou pode valer para mais casos. repete: apenas "
    "repete, resume ou detalha o resultado, ou relata um dado que não é extensão. contraria: nega ou inverte o resultado. "
    "afirma causa: transforma associação em causa. outro assunto: o fenômeno, a relação ou o método é outro, ou só há "
    "semelhança de tema. Expressões como «esse padrão», «tal estratégia» ou «essa relação» retomam a frase anterior da "
    "tese, que pode ser esse resultado. Os casos novos da extensão não aparecem em sources: isso é o esperado e não é motivo "
    "para responder outro assunto. "
    "Se sources não tiver resultado próximo, deixe finding, quote e extension vazios e responda outro assunto."
)


def extended_finding(run, claim, rows):
    """Partial support when the source has the finding and the text widens it. Returns the judgment or None."""
    if not rows or not nli.enabled():
        return None
    aliases = {str(index): row for index, row in enumerate(rows, 1)}
    payload = {"material": claim["quote"],
               "sources": [{"chunk_id": alias, "text": readable(row["text"])} for alias, row in aliases.items()]}
    key, answer = cached_response(run["project"], "deep_analysis", REVISION, [payload, rows])
    if answer is None:
        schema = object_schema(chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING, finding=STRING,
                               extension=STRING, relation={"type": "string", "enum": list(RELATIONS)})
        try:
            answer = call(run["project"], run["id"], "deep_analysis", INSTRUCTION, payload, schema)
        except (InvalidJSON, Refused, Truncated):
            return None
        save_response(run["project"], key, answer)
    finding, extension = (answer.get("finding") or "").strip(), (answer.get("extension") or "").strip()
    if answer.get("relation") != WIDENS or not finding or not extension or answer.get("chunk_id") not in aliases:
        return None
    try:
        quote = cited_quote(Quote(chunk_id=answer["chunk_id"], quote=answer.get("quote") or ""), aliases)
    except ValidationError:
        return None
    evidence = literal_evidence([quote], rows, allow_short_source=True)
    if not evidence or any(item["review_required"] for item in evidence):
        return None
    # The finding was written by the reader: the quoted sentence itself must support it.
    source = readable(aliases[answer["chunk_id"]]["text"])
    scores = nli.classify([(evidence[0]["quote"], finding), (nli.premise_for(evidence[0]["quote"], source), finding)])
    entails, contradicts = max(score[0] for score in scores), min(score[2] for score in scores)
    if entails < CONFIRMED or contradicts >= .3:
        return None
    return {"verdict": "parcial", "evidence": evidence, "scope_match": "parcial", "needs_review": True,
            "missing_information": [], "issue_types": ["generalização"], "settled_by": "resultado_estendido",
            "rationale": f"A fonte confirma o resultado de base: {finding.rstrip('.')}. Ela não trata da extensão: {extension.rstrip('.')}.",
            "recommendation": "Limite a afirmação ao que a fonte estudou ou cite uma fonte para a extensão."}


BROKEN = re.compile(r"(?<=[^\W\d_])[-\u00ad]\s*\n\s*(?=[^\W\d_])|[\ufb00-\ufb04]")
LINE_NUMBER = re.compile(r"(?<=[^\W\d_]|[,;)]) (\d{1,3}) (?=[^\W\d_]|\d+(?:[.,]\d+)? )")
# Words that take a number after them, or a unit or counted thing before the next words: the number is of the text.
TAKES_NUMBER = re.compile(
    r"(?i)(?:\b(?:aged?|was|were|is|are|than|by|from|between|and|or|of|at|about|around|approximately|over|under|only|nearly|day|week|"
    r"month|year|grade|type|phase|stage|version|table|figure|group|level|score|covid|idade|de|entre|e|ou|por|com|cerca|"
    r"foi|foram|eram|são|dia|semana|mês|ano|grau|tipo|fase|tabela|figura|grupo|nível|das|dos|os|as|the|these|those|n))$")
# An article or «into» after the number: nothing is being counted.
NOT_COUNTED = re.compile(r"(?i)^(?:the|into|through|as|an?)\b")
COUNTED = re.compile(r"(?i)^(?:\S+\s+){0,2}?(?:\S{3,}s|men|women|people|children|mice|per|kg|mg|ml|cm|mm|km|min|h|de)\b")


def without_line_numbers(text, documents):
    """Sentence pasted from a PDF, without the line number in its middle. Other text returns unchanged."""
    if not BROKEN.search(text):
        return text
    joined = readable(text)
    for match in list(LINE_NUMBER.finditer(joined))[::-1]:
        before, after = joined[:match.start()].split(), joined[match.end():]
        if not before or TAKES_NUMBER.search(before[-1]) or (COUNTED.match(after) and not NOT_COUNTED.match(after)) or in_source(match[1], documents):
            continue
        joined = joined[:match.start()] + " " + after
    return joined


def in_source(number, documents):
    with db() as conn:
        rows = conn.execute("SELECT text FROM pages WHERE document IN (SELECT value FROM json_each(?))", (dump(list(documents)),))
        pattern = re.compile(rf"(?<![\d.,]){number}(?![\d]|[.,]\d)\s+[^\W\d_]")
        return any(pattern.search(readable(row[0])) for row in rows)


NAME = re.compile(r"(?<![^\W_])(?=[^\W_-]*[A-Z][^\W_-]*[A-Z])(?=[^\W_-]*\d)[^\W_]{4,}(?![^\W_])")


def absent_names(text, documents):
    """Names of genes, proteins and instruments (KANSL1, SLC25A13) in the text, when none of them is in the source."""
    names = set(NAME.findall(text))
    if not names:
        return []
    with db() as conn:
        whole = " ".join(row[0] for row in conn.execute(
            "SELECT text FROM pages WHERE document IN (SELECT value FROM json_each(?))", (dump(list(documents)),)))
    whole = re.sub(r"[\s‐‑–-]", "", whole).casefold()
    return [] if any(name.casefold() in whole for name in names) else sorted(names)

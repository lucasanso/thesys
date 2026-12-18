"""R-51, first part: abbreviations the thesis uses without defining them and that no work of its library uses.

An abbreviation ("SMI", "EWGSOP2", "IC95%") is defined when the text spells it out somewhere: "Long form (SIGLA)",
"SIGLA (long form)", "SIGLA, sigla de ...", "SIGLA significa/refere-se a ...", or a line of the list of
abbreviations ("SIGLA – long form"). It is supported when a ready article of the library contains it as a word.
What is neither is flagged once, at its first use, for the researcher to define or cite.

No model and no LLM. Citations in the ABNT form are removed first: their surnames are in capitals too.
"""
import re
import unicodedata
from collections import Counter

from .db import db, dump
from .retrieval import bibliography_boundary

ABBREVIATION = re.compile(r"(?<![\w-])([A-Z][A-Z0-9]*[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)?)(?![\w-])")
CITATION = re.compile(r"\((?:[^()]*?(?:19|20)\d\d[a-z]?)\)")
COMMON = set("""DE DA DO DAS DOS EM NO NA NOS NAS OS AS UM UMA PARA COM POR SE OU AO AOS QUE NAO SIM ETC
THE AND OF IN FOR TO ON AT BY OR AN AS IS BE WITH FROM NOT VS II III IV VI VII VIII IX XI XII XX XXI
OK EUA USA UK UE BR SP RJ MG RS PR SC GO DF BA PE CE PA AM ES MT MS PB RN AL SE PI MA TO RO AC AP RR""".split())


def text_of(parts):
    """The thesis text up to its reference list, without the citations."""
    chunks = []
    for part in parts:
        text = part.get("text") or ""
        boundary = bibliography_boundary(text)
        chunks.append(CITATION.sub(" ", text[:boundary.start()] if boundary else text))
        if boundary:
            break
    return "\n".join(chunks)


LINKS = {"de", "da", "do", "das", "dos", "e", "em", "para", "of", "the", "and", "for", "in", "on", "a", "o", "to"}


def initials(abbreviation, phrase):
    """Whether the words of phrase start with the letters of the abbreviation: its first letter and at least half."""
    letters = [char for char in abbreviation if char.isalpha()]
    words = [word for word in re.findall(r"[^\W\d_]+", phrase) if word.casefold() not in LINKS]
    heads = [unicodedata.normalize("NFKD", word)[0].upper() for word in words[-(len(letters) + 3):]]
    return bool(letters and heads) and letters[0] in heads and 2 * sum(letter in heads for letter in letters) >= len(letters)


def defined(text, abbreviation):
    """Spelled out somewhere: "Long form (SIGLA)", "SIGLA (long form)", "SIGLA – long form", "SIGLA significa ..."."""
    name = re.escape(abbreviation)
    before = (match[1] for match in re.finditer(r"([^()\n]{3,160})\(\s*" + name + r"\s*[);,]", text))
    inside = (match[1] for match in re.finditer(r"(?<![\w-])" + name + r"\s*\(\s*([^\W\d_][^()]{4,})\)", text))
    after = (match[1] for match in re.finditer(
        r"(?<![\w-])" + name + r"(?:\s*[-–—:]\s*|\s*,\s*(?:sigla|abreviatura|acr[ôo]nimo)\s+(?:de|para|em)\s+|"
        r"\s+(?:significa|refere-se a|corresponde a|designa)\s+)([^\n.;()]{4,120})", text))
    return any(initials(abbreviation, phrase) for phrase in (*before, *inside)) or any(
        initials(abbreviation, " ".join(phrase.split()[:len(abbreviation) + 3])) for phrase in after)


def in_library(project, abbreviation, documents):
    """Whether a ready article of the project, other than the given documents, has the abbreviation as a word."""
    term = abbreviation.casefold().replace("-", " ")
    with db() as conn:
        row = conn.execute("""SELECT 1 FROM lexical JOIN chunks c ON c.id=lexical.id JOIN documents d ON d.id=c.document
                              WHERE lexical MATCH ? AND lexical.project=? AND d.project=? AND d.kind='article'
                                AND d.status='ready' AND d.id NOT IN (SELECT value FROM json_each(?)) LIMIT 1""",
                           (f'"{term}"', project, project, dump(list(documents)))).fetchone()
    return row is not None


def undefined(parts, project, *, exclude=(), minimum=1):
    """[(abbreviation, location of first use, uses)] used in prose, not defined and absent from the library."""
    text = text_of(parts)
    prose = "\n".join(line for line in text.splitlines() if not line.isupper())  # headings in capitals
    uses = Counter(match[1] for match in ABBREVIATION.finditer(prose))
    first = {}
    for part in parts:
        for match in ABBREVIATION.finditer(CITATION.sub(" ", part.get("text") or "")):
            first.setdefault(match[1], part.get("location"))
    flagged = []
    for abbreviation, count in sorted(uses.items()):
        # Without a digit, a word of more than six capitals is a heading ("LITERATURA"), not an abbreviation.
        if (abbreviation in COMMON or count < minimum or len(abbreviation) > 10
                or (len(abbreviation) > 6 and not re.search(r"\d", abbreviation))
                or defined(text, abbreviation) or in_library(project, abbreviation, exclude)):
            continue
        flagged.append((abbreviation, first.get(abbreviation), count))
    return flagged

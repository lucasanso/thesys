"""Validate chat sentence claims and build the source lists from their surviving citations."""
import re
from collections import Counter
from difflib import SequenceMatcher

from . import nli
from .evidence import normalize
from .numbers import compare, different_scope, quantities
from .retrieval import readable, search_terms
from .segmentation import sentence_ends

MARKER = re.compile(r"\[(M?\d+)\]")
BRACKET = re.compile(r"\[[^\[\]\n]*\]")
WORDS = re.compile(r"[^\W_]+")
RISK_WORDS = re.compile(
    r"\b(?:nao|nem|nunca|jamais|nenhum\w*|not|never|no|neither|without|sem|somente|so|apenas|"
    r"exclusiv\w*|only|always|sempre|todos|todas|every|all|some|algum\w*|pode\w*|podem|poder\w*|"
    r"supost\w*|hipotes\w*|refut\w*|rejeit\w*|aleg\w*|unproven|hypoth\w*|reject\w*|might|may|could|can|caus\w*|previne|prevents|maior|menor|mais|menos|greater|lower)\b"
)
ATTRIBUTION = re.compile(
    r"^(?:o material|o trecho|o texto|a passagem|o paragrafo|the material|the text|the excerpt) "
    r"(?:afirma|diz|informa|declara|menciona|relata|descreve|states|says|reports|describes)\b[: ]*"
)
INTRO = {"a base indica que", "a fonte relata que", "o estudo relata que", "segundo a fonte",
         "the source reports that", "the study found that"}


def sentence_parts(text):
    for line in text.splitlines():
        # Providers sometimes put the reference after the full stop. Attach it before splitting.
        line = re.sub(r"([.!?])\s+((?:\[M?\d+\][ \t]*)+)(?=$|\s|[A-ZÀ-Ý])",
                      lambda m: " " + m[2].strip() + m[1] + " ", line)
        first = 0
        for last in [*sentence_ends(line), len(line)]:
            piece = line[first:last].strip()
            first = last
            if piece and MARKER.fullmatch(piece) is None:
                yield piece


def factual_text(sentence):
    text = MARKER.sub("", sentence).strip(' \t-–•."“”«»:')
    for phrase in INTRO:
        if normalize(text).startswith(phrase + " "):
            return text[len(phrase):].lstrip(" ,")
    return text


def numbers_in(text):
    return Counter((tuple(sorted(values)), unit) for values, unit, _ in quantities(text))


def full_sentence(claim, source):
    normal = normalize(claim).strip(' 	-–•.,!?:"“”«»')
    return any(normalize(sentence).strip(' 	-–•.,!?:"“”«»') == normal for sentence in sentence_parts(source))


def lexical_support(claim, source):
    if full_sentence(claim, source):
        return True
    terms = set(search_terms(claim))
    if len(terms) < 4:
        return False
    risk = Counter(RISK_WORDS.findall(normalize(claim)))
    # Require one source sentence to cover nearly all words in their original order.
    # Relevance or overlap across a collection of passages is not entailment.
    for sentence in sentence_parts(source):
        if numbers_in(claim) - numbers_in(sentence) or risk != Counter(RISK_WORDS.findall(normalize(sentence))):
            continue
        source_terms = search_terms(sentence)
        if terms != set(source_terms):
            continue
        if SequenceMatcher(None, search_terms(claim), source_terms, autojunk=False).ratio() >= .95:
            return True
    return False


def knowledge_support(claim, sources, scores=None):
    valid = []
    for alias, row in sources.items():
        text = readable(row["text"])
        if full_sentence(claim, text):
            valid.append(alias)
        elif scores is None:
            if lexical_support(claim, text):
                valid.append(alias)
        elif (score := scores.get((claim, alias))) and score[0] >= nli.STRONG and score[2] < .1:
            if not different_scope(claim, text) and not compare(claim, text)[0]:
                valid.append(alias)
    return valid


# The sentence stays, but says what was checked: the values, not the reading of them.
NUMBER_ONLY = " (número conferido no trecho)"
SPELLED = {"1": "one|um|uma|uno", "2": "two|dois|duas|dos", "3": "three|tres", "4": "four|quatro|cuatro", "5": "five|cinco",
           "6": "six|seis", "7": "seven|sete|siete", "8": "eight|oito|ocho", "9": "nine|nove|nueve", "10": "ten|dez|diez"}
INTERVAL = re.compile(r"\b(?:ic|ci|intervalo de confianca|confidence interval)\b")


def number_support(claim, sources, scores):
    """Sources where every value of the claim appears together, for a claim the NLI model neither confirms nor denies.

    The local model misses many correct translations of dense sentences (odds ratios, sample sizes), and the right answer
    was thrown away. A value that is not in the passage, or a passage that denies the claim, still refuses it."""
    if scores is None or not any(not re.fullmatch(r"(?:19|20)\d\d", number) for number in re.findall(r"\d+(?:[.,]\d+)*", claim)):
        return []
    valid = []
    for alias, row in sources.items():
        score = scores.get((claim, alias))
        if not score or score[2] >= .3:
            continue
        sentences = list(sentence_parts(readable(row["text"])))
        for i in range(len(sentences)):
            window = " ".join(sentences[max(0, i - 1):i + 2])
            missing, conflicts = compare(claim, window)
            if INTERVAL.search(normalize(claim)):
                missing = [value for value in missing if value.replace(" ", "") != "95%"]
            missing = [value for value in missing if not (
                value in SPELLED and re.search(rf"\b(?:{SPELLED[value]})\b", normalize(window)))]
            if not missing and not conflicts and not different_scope(claim, window):
                valid.append(alias)
                break
    return valid


def support_scores(pairs, knowledge):
    """Check the whole passage, then shorter premises if irrelevant context obscured the match."""
    passages = {alias: readable(row["text"]) for alias, row in knowledge.items()}
    estimates = nli.classify([(passages[alias][:1400], claim) for claim, alias in pairs])
    if len(estimates) != len(pairs):
        return None
    scores = dict(zip(pairs, estimates))
    windows = []
    for pair, (entails, _, contradicts) in scores.items():
        claim, alias = pair
        text = passages[alias]
        if entails >= nli.STRONG or contradicts >= nli.STRONG or len(text) < 400:
            continue
        sentences = list(sentence_parts(text))
        for i in range(0, len(sentences), 2):
            premise = " ".join(sentences[max(0, i - 1):i + 2])
            if premise != text and not different_scope(claim, premise) and not compare(claim, premise)[0]:
                windows.append((pair, premise))
    if windows:
        windows = windows[:24]
        estimates = nli.classify([(text, pair[0]) for pair, text in windows])
        for (pair, _), score in zip(windows, estimates):
            if score[0] > scores[pair][0] and score[2] < .1:
                scores[pair] = score
    return scores


def verify_answer(text, knowledge, material):
    pieces = [(sentence, factual_text(sentence), list(dict.fromkeys(MARKER.findall(sentence))))
              for sentence in sentence_parts(text)]
    scores = None
    if nli.enabled():
        batches = list(dict.fromkeys((claim, alias) for _, claim, ids in pieces for alias in ids
                       if claim and alias in knowledge and not full_sentence(claim, knowledge[alias]["text"])))
        if batches:
            try:
                scores = support_scores(batches, knowledge)
            except Exception:
                scores = None
    kept, rejected = [], []
    for sentence, claim, ids in pieces:
        if not ids or any(not MARKER.fullmatch(piece) for piece in BRACKET.findall(sentence)):
            rejected.append(sentence)
            continue
        if any(alias not in knowledge and alias not in material for alias in ids):
            rejected.append(sentence)
            continue
        if not claim:
            continue
        references = {alias: knowledge[alias] for alias in ids if alias in knowledge}
        if references and (valid := knowledge_support(claim, references, scores)):
            # A factual sentence cites only passages that support that sentence individually.
            bare = re.sub(r" +([.!?])$", r"\1", MARKER.sub("", sentence)).strip()
            endings = re.search(r"[.!?]+$", bare)
            kept.append((bare[:endings.start()].rstrip() if endings else bare,
                         valid, endings[0] if endings else "."))
            continue
        if references and (valid := number_support(claim, references, scores)):
            kept.append((re.sub(r" +([.!?])$", r"\1", MARKER.sub("", sentence)).strip().rstrip(".!?"), valid, NUMBER_ONLY + "."))
            continue
        materials = {alias: material[alias] for alias in ids if alias in material}
        attributed = ATTRIBUTION.match(normalize(claim))
        stated = claim[attributed.end():].strip(' \t."“”«»') if attributed else claim
        verified = [alias for alias, row in materials.items() if lexical_support(stated, row["text"])]
        if verified:
            kept.append((f'O material afirma que «{stated}»', verified, "."))
        else:
            rejected.append(sentence)
    return kept, rejected


def form_edit_valid(original, edited):
    if not edited.strip() or numbers_in(edited) != numbers_in(original):
        return False
    # Formatting and small spelling changes are allowed. New words and changed
    # qualifiers, numbers, or negations cannot enter an unverified revision.
    before, after = WORDS.findall(normalize(original)), WORDS.findall(normalize(edited))
    if Counter(RISK_WORDS.findall(normalize(original))) != Counter(RISK_WORDS.findall(normalize(edited))):
        return False
    matcher = SequenceMatcher(None, before, after, autojunk=False)
    for op, a, b, c, d in matcher.get_opcodes():
        if op in {"equal", "delete"}:
            continue
        if op != "replace" or b - a != d - c or any(
                len(old) < 5 or SequenceMatcher(None, old, new).ratio() < .8
                for old, new in zip(before[a:b], after[c:d])):
            return False
    return True

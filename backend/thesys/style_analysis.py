"""Local style observations and optional estimates calibrated on labeled samples."""
import json
import math
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from statistics import mean, pstdev
from unicodedata import combining, normalize

VERSION = "pt-academico-1"
MIN_WORDS = 120
MAX_WORDS = 320
MIN_SENTENCES = 5
MIN_BIN = 20
BINS = 5
WORD = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", re.UNICODE)
SENTENCE_BREAK = re.compile(r"(?<!\bdr)(?<!\bdra)(?<!\bsr)(?<!\bsra)(?<!\bet al)[.!?][”\"')\]]*\s+|\n\s*\n", re.I)
CONNECTORS = (
    "alem disso", "alem do mais", "dessa forma", "desse modo", "nesse sentido", "nesse contexto",
    "por outro lado", "vale ressaltar", "e importante destacar", "em conclusao", "em suma",
    "portanto", "assim", "contudo", "no entanto", "por fim",
)


def words(text):
    normalized = "".join(char for char in normalize("NFKD", text.casefold()) if not combining(char))
    return WORD.findall(normalized)


def windows(text):
    tokens = list(WORD.finditer(text))
    first = 0
    while first < len(tokens):
        last = min(len(tokens), first + MAX_WORDS)
        if last < len(tokens):
            lower = first + MAX_WORDS - 80
            # Retain enough text for the next window when there is a boundary nearby.
            if len(tokens) - last < MIN_WORDS and len(tokens) - MIN_WORDS >= first + MIN_WORDS:
                last = len(tokens) - MIN_WORDS
                lower = max(first + MIN_WORDS, last - 40)
            for index in range(last - 1, lower - 1, -1):
                if SENTENCE_BREAK.search(text[tokens[index - 1].end():tokens[index].start()]):
                    last = index
                    break
        start = tokens[first].start()
        end = tokens[last].start() if last < len(tokens) else len(text)
        yield start, end, text[start:end]
        first = last


def observations(text):
    tokens = words(text)
    sentences = [sentence for piece in SENTENCE_BREAK.split(text) if len(sentence := words(piece)) >= 4]
    lengths = [len(sentence) for sentence in sentences]
    result = {"words": len(tokens), "sentences": len(sentences), "score": None, "signals": []}
    if len(tokens) < MIN_WORDS or len(sentences) < MIN_SENTENCES:
        return result

    cv = pstdev(lengths) / mean(lengths)
    openings = [" ".join(sentence[:3]) for sentence in sentences]
    same_start = (len(openings) - len(set(openings))) / len(openings)
    transitions = [opening for sentence in sentences for opening in CONNECTORS
                   if (" ".join(sentence[:6]) + " ").startswith(opening + " ")]
    transition_rate = len(transitions) / len(sentences)
    trigrams = Counter(zip(tokens, tokens[1:], tokens[2:]))
    repeats = sum(count - 1 for count in trigrams.values() if count > 1) / (len(tokens) - 2)
    metrics = (
        ("regularidade", "Variação no comprimento das frases", cv, max(0.0, (0.65 - cv) / 0.65)),
        ("aberturas", "Proporção de aberturas de frase repetidas", same_start, min(1.0, same_start / 0.30)),
        ("conectores", "Proporção de frases iniciadas por conectores usuais", transition_rate,
         min(1.0, transition_rate / 0.60)),
        ("repeticao", "Proporção de sequências repetidas de três palavras", repeats, min(1.0, repeats / 0.20)),
    )
    result["signals"] = [{"id": key, "label": label, "value": round(value, 4)} for key, label, value, _ in metrics]
    result["score"] = round(100 * mean(signal for _, _, _, signal in metrics), 1)
    return result


def bin_index(score):
    return min(BINS - 1, int(score * BINS / 100))


def wilson(positives, total):
    z = 1.96
    ratio = positives / total
    denominator = 1 + z ** 2 / total
    center = (ratio + z ** 2 / (2 * total)) / denominator
    margin = z * math.sqrt(ratio * (1 - ratio) / total + z ** 2 / (4 * total ** 2)) / denominator
    return max(0, center - margin), min(1, center + margin)


def acceptable(calibration):
    try:
        validation = calibration["validation"]
        bins = calibration["bins"]
        return (calibration["version"] == VERSION and isinstance(calibration["corpus"], str)
                and len(calibration["corpus"]) > 0
                and len(bins) == BINS
                and all(type(item["ai"]) is int and type(item["total"]) is int
                        and 0 <= item["ai"] <= item["total"] for item in bins)
                and type(validation["samples"]) is int and validation["samples"] >= 60
                and 0.70 <= validation["coverage"] <= 1.0
                and 0 <= validation["brier"] < validation["baseline_brier"] <= 1)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


@lru_cache(maxsize=4)
def read_calibration(path, modified):
    try:
        with Path(path).open(encoding="utf-8") as source:
            content = source.read(80_001)
        calibration = json.loads(content) if len(content) <= 80_000 else None
        return calibration if acceptable(calibration) else None
    except (OSError, UnicodeError, ValueError):
        return None


def configured_calibration():
    path = os.environ.get("STYLE_CALIBRATION_PATH", "").strip()
    if not path:
        return None
    try:
        return read_calibration(path, Path(path).stat().st_mtime_ns)
    except OSError:
        return None


def inspect_excerpt(text, calibration=None):
    result = observations(text)
    score = result["score"]
    estimate = None
    if score is not None and calibration:
        bucket = calibration["bins"][bin_index(score)]
        if bucket["total"] >= MIN_BIN:
            total, positives = bucket["total"], bucket["ai"]
            low, high = wilson(positives, total)
            estimate = {"percent": round((positives + 1) / (total + 2) * 100, 1),
                        "interval": [round(low * 100, 1), round(high * 100, 1)], "samples": total}
    reason = "amostra_curta" if score is None else "sem_calibracao" if not calibration else "faixa_sem_amostra"
    return {**result, "estimate": estimate, "reason": None if estimate else reason}


def inspect_pages(pages, profile_confirmed):
    calibration = configured_calibration()
    active = calibration if profile_confirmed else None
    results = []
    for page in pages:
        if page["review"]:
            results.append({"page": page["number"], "start": None, "end": None, "excerpt": "", "words": 0,
                            "sentences": 0, "score": None, "estimate": None, "signals": [], "reason": "extracao_em_revisao"})
            continue
        for start, end, excerpt in list(windows(page["text"])) or [(0, 0, "")]:
            entry = inspect_excerpt(excerpt, active)
            if entry["reason"] == "sem_calibracao" and calibration:
                entry["reason"] = "perfil_nao_confirmado"
            results.append({"page": page["number"], "start": start, "end": end, "excerpt": excerpt, **entry})
    return {"version": VERSION, "minimum_words": MIN_WORDS, "minimum_sentences": MIN_SENTENCES,
            "calibration": {"corpus": calibration["corpus"], **calibration["validation"]} if calibration else None,
            "results": results}

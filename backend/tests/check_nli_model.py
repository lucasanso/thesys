"""Check the configured NLI model on known pairs before enabling it for audits.

    NLI_MODEL=Xenova/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7 PYTHONPATH=backend python backend/tests/check_nli_model.py

Exits with an error if the model reads a contradiction as entailment or the reverse, the error that matters most
in an audit. A neutral answer for an indirect case is tolerated.
"""
import os
import sys

from thesys import nli

CLAIM = "O treino resistido reduziu quedas em idosos."
CASES = [
    ("We recruited 120 older adults. Resistance training reduced falls by 21% compared with control.", CLAIM, "E"),
    ("We recruited 120 older adults. Resistance training increased falls by 21% compared with control.", CLAIM, "C"),
    ("Resistance training did not reduce falls in older adults.", CLAIM, "C"),
    ("Vitamin D levels were measured in 300 patients.", CLAIM, "N"),
    ("O estudo foi conduzido em ratos e mostrou redução da glicemia.", "A intervenção reduz a glicemia em humanos.", "N"),
    ("Exercise was associated with better cognition, but causality could not be established.",
     "O exercício causa melhora cognitiva.", "N"),
]


def main():
    if not nli.enabled():
        sys.exit("Defina NLI_MODEL.")
    scores = nli.classify([(premise, hypothesis) for premise, hypothesis, _ in CASES])
    flipped = 0
    for (premise, _, expected), (entail, neutral, contradict) in zip(CASES, scores):
        found = "ENC"[max(range(3), key=lambda index: (entail, neutral, contradict)[index])]
        flipped += {expected, found} == {"E", "C"} or (expected == "N" and max(entail, contradict) >= nli.STRONG)
        print(f"esperado={expected} obtido={found} E={entail:.2f} N={neutral:.2f} C={contradict:.2f} | {premise[:60]}")
    print(f"modelo={os.environ['NLI_MODEL']} arquivo={os.environ.get('NLI_FILE', nli.DEFAULT_FILE)} inversões={flipped}")
    sys.exit(1 if flipped else 0)


if __name__ == "__main__":
    main()

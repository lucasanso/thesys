"""Build an optional Portuguese academic style calibration from labeled JSONL."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from .style_analysis import BINS, MAX_WORDS, MIN_BIN, VERSION, acceptable, bin_index, observations, words

MIN_PER_CLASS = 30
MIN_GROUPS_PER_CLASS = 5


def calibrate(rows, corpus):
    splits = {"calibracao": [], "validacao": []}
    groups = {}
    text_hashes = set()
    for row in rows:
        label, split, group, text = (row[key] for key in ("label", "split", "group", "text"))
        if label not in ("humano", "ia") or split not in splits or not isinstance(group, str) or not group.strip():
            raise ValueError("Rótulo, partição ou grupo inválido.")
        if not isinstance(text, str) or len(text) > 10_000:
            raise ValueError("Informe o texto de um trecho por registro.")
        if groups.setdefault(group, split) != split:
            raise ValueError("Um grupo de origem não pode aparecer nas duas partições.")
        digest = hashlib.sha256(" ".join(words(text)).encode()).hexdigest()
        if digest in text_hashes:
            raise ValueError("O corpus contém um trecho duplicado.")
        text_hashes.add(digest)
        measures = observations(text)
        if measures["score"] is None or measures["words"] > MAX_WORDS:
            raise ValueError("Use trechos de 120 a 320 palavras com pelo menos cinco frases.")
        splits[split].append((label == "ia", bin_index(measures["score"]), group))
    for split, entries in splits.items():
        counts = Counter(label for label, _, _ in entries)
        for label in (False, True):
            if counts[label] < MIN_PER_CLASS or len({group for item, _, group in entries if item == label}) < MIN_GROUPS_PER_CLASS:
                raise ValueError(f"A partição {split} exige 30 trechos e cinco grupos por classe.")

    bins = [{"ai": 0, "total": 0} for _ in range(BINS)]
    for label, index, _ in splits["calibracao"]:
        bins[index]["ai"] += int(label)
        bins[index]["total"] += 1
    prevalence = mean(label for label, _, _ in splits["calibracao"])
    scored = [(label, (bins[index]["ai"] + 1) / (bins[index]["total"] + 2))
              for label, index, _ in splits["validacao"] if bins[index]["total"] >= MIN_BIN]
    if not scored:
        raise ValueError("Nenhuma faixa da validação contém amostra suficiente para publicar estimativas.")
    validation = {
        "samples": len(splits["validacao"]),
        "coverage": len(scored) / len(splits["validacao"]),
        "brier": mean((label - estimate) ** 2 for label, estimate in scored),
        "baseline_brier": mean((label - prevalence) ** 2 for label, _ in scored),
    }
    artifact = {"version": VERSION, "corpus": corpus.strip(), "bins": bins, "validation": validation}
    if not acceptable(artifact):
        raise ValueError("A calibração não superou a frequência-base na validação ou teve cobertura abaixo de 70%.")
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--corpus", required=True, help="Nome e perfil descritivo do corpus acadêmico em português.")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        with args.dataset.open(encoding="utf-8") as source:
            artifact = calibrate((json.loads(line) for line in source if line.strip()), args.corpus)
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(artifact, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(artifact["validation"], ensure_ascii=False))


if __name__ == "__main__":
    main()

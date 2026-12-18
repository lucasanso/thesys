"""T-01 / T-02 / T-03: fine-tunes a cross-encoder on the AMD GPU (PyTorch ROCm) and exports it to ONNX.

Runs in a throwaway container from the OCR image (it already has PyTorch for ROCm):
    docker run --rm --device /dev/dxg -v /usr/lib/wsl:/usr/lib/wsl -e HSA_ENABLE_DXG_DETECTION=1 \
      -v <repo>/eval/training:/t -v thesys-amd_models:/srv/models --entrypoint sh thesys-ocr-rocm-wsl -c \
      "pip install -q transformers==4.57.1 && python /t/train_cross_encoder.py verify /t/data/verify.jsonl \
       --base MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7 --out /srv/models/trained"

Tasks: rerank (binary relevance, base BAAI/bge-reranker-v2-m3), verify and distill (3-way NLI, base mDeBERTa).
The output folder is named after the SHA-256 of the training file; it holds model.onnx, the tokenizer and a
card.json with the data hash, base model and loss. The model only replaces the default if the validation run
improves the lower bound of the interval (requisitos-nota-10 R-05).
"""
import argparse, hashlib, json, os, random, time

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

NLI = {"entailment": 0, "neutral": 1, "contradiction": 2}


def examples(task, path):
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    if task == "rerank":
        for row in rows:
            yield row["query"], row["positive"], 1.
            for negative in row["negatives"]:
                yield row["query"], negative, 0.
    else:
        for row in rows:
            yield row["premise"], row["hypothesis"], NLI[row["label"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task", choices=["rerank", "verify", "distill"])
    parser.add_argument("data")
    parser.add_argument("--base")
    parser.add_argument("--out", required=True)
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--max-length", type=int, default=320)
    args = parser.parse_args()
    base = args.base or ("BAAI/bge-reranker-v2-m3" if args.task == "rerank"
                         else "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7")
    digest = hashlib.sha256(open(args.data, "rb").read()).hexdigest()[:16]
    out = os.path.join(args.out, f"{args.task}-{digest}")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(base)
    model = AutoModelForSequenceClassification.from_pretrained(base).to(device)
    data = list(examples(args.task, args.data))
    random.Random(7).shuffle(data)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=.01)
    loss_fn = torch.nn.BCEWithLogitsLoss() if args.task == "rerank" else torch.nn.CrossEntropyLoss()
    model.train()
    started, last = time.time(), None
    for epoch in range(args.epochs):
        for start in range(0, len(data), args.batch):
            batch = data[start:start + args.batch]
            encoded = tokenizer([a for a, _, _ in batch], [b for _, b, _ in batch], truncation=True,
                                max_length=args.max_length, padding=True, return_tensors="pt").to(device)
            logits = model(**encoded).logits
            if args.task == "rerank":
                loss = loss_fn(logits[:, 0], torch.tensor([y for _, _, y in batch], device=device))
            else:
                loss = loss_fn(logits, torch.tensor([y for _, _, y in batch], device=device))
            loss.backward()
            optimizer.step()
            optimizer.zero_grad()
            last = float(loss)
        print(f"época {epoch + 1}: perda {last:.4f} ({time.time() - started:.0f} s)", flush=True)
    os.makedirs(out, exist_ok=True)
    model.eval().to("cpu")
    sample = tokenizer(["a"], ["b"], return_tensors="pt")
    torch.onnx.export(model, (sample["input_ids"], sample["attention_mask"]), os.path.join(out, "model.onnx"),
                      input_names=["input_ids", "attention_mask"], output_names=["logits"], opset_version=17,
                      dynamic_axes={"input_ids": {0: "batch", 1: "tokens"}, "attention_mask": {0: "batch", 1: "tokens"},
                                    "logits": {0: "batch"}})
    tokenizer.save_pretrained(out)
    json.dump({"task": args.task, "base": base, "data_sha256": digest, "examples": len(data), "final_loss": last},
              open(os.path.join(out, "card.json"), "w"), indent=1)
    print("modelo salvo em", out)


if __name__ == "__main__":
    main()

"""Check that embeddings and reranking run on the GPU: python -m thesys.gpu_smoke"""
import os
import time

import onnxruntime as ort

from .model_batches import onnx_providers
from .retrieval import embedding, reranker


def main():
    print("ONNX Runtime", ort.__version__, "| disponíveis:", ort.get_available_providers())
    selected = onnx_providers()
    print("Selecionados pelo Thesys:", selected)
    passages = ["Low handgrip strength was associated with a higher incidence of falls in older women. " * 6] * 64
    started = time.perf_counter()
    list(embedding().embed(passages))
    print(f"Embedding: 64 passagens em {time.perf_counter() - started:.1f} s")
    started = time.perf_counter()
    list(reranker().rerank("A perda de força aumenta o risco de quedas.", passages, batch_size=8))
    print(f"Reranker: 64 passagens em {time.perf_counter() - started:.1f} s")
    if selected[0] == "CPUExecutionProvider":
        raise SystemExit("A GPU não foi usada: confira /dev/kfd, /dev/dri e o driver ROCm. O Thesys segue funcionando na CPU.")
    print("GPU em uso.")


if __name__ == "__main__":
    os.environ.setdefault("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3-int8")
    main()

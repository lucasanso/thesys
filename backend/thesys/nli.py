"""Local natural language inference: does a source sentence entail, contradict or say nothing about a claim?

Embeddings tell whether two texts share a subject; they cannot tell "reduced" from "increased". An NLI model
reads the pair and answers entailment, neutral or contradiction. It runs locally, needs no API key, and serves
as an independent second reading next to the language model.

Enabled by NLI_MODEL (a Hugging Face repository with an ONNX export and tokenizer.json). NLI_FILE picks the
ONNX file; the default full-precision export is the one validated for contradiction detection, since the
int8 export read "increased" against "reduced" as entailment.
"""
import json
import logging
import os
import time
from functools import lru_cache

from .segmentation import sentence_ends
from .execution import CPU_COUNT, env_int, local_cache, onnx_threads
from .model_batches import Batches, onnx_providers

LOG = logging.getLogger(__name__)
DEFAULT_FILE = "onnx/model.onnx"
BATCH = 8
MAX_TOKENS = 320
# Thresholds are deliberately strict: the model only adds hints and warnings, never a verdict on its own.
STRONG = 0.9


def enabled():
    return bool(os.environ.get("NLI_MODEL"))


@lru_cache
def model():
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer

    repository = os.environ["NLI_MODEL"]
    cache = os.environ.get("MODEL_CACHE")
    # A local folder (a model trained here, T-02) holds the same three files as the repository.
    fetch = ((lambda name: os.path.join(repository, name)) if os.path.isdir(repository)
             else (lambda name: hf_hub_download(repository, name, cache_dir=cache)))
    path = fetch(os.environ.get("NLI_FILE", DEFAULT_FILE))
    tokenizer = Tokenizer.from_file(fetch("tokenizer.json"))
    tokenizer.enable_truncation(MAX_TOKENS)
    tokenizer.enable_padding()
    labels = json.loads(open(fetch("config.json")).read())["id2label"]
    order = {name.casefold()[:3]: int(index) for index, name in labels.items()}
    options = ort.SessionOptions()
    # Pairs go through one shared queue, so a single session may use every core (onnx_threads() divides the
    # cores by the audit concurrency and fell to 1 thread, which made the chat wait ~25 s).
    options.intra_op_num_threads = env_int("NLI_THREADS", max(onnx_threads(), CPU_COUNT), high=64)
    options.inter_op_num_threads = 1
    # Without the arena, memory returns to the system between batches instead of staying at its peak.
    options.enable_cpu_mem_arena = False
    # Pairs have every length: on MIGraphX each new shape would trigger a compile, so NLI stays on the CPU
    # unless NLI_PROVIDER asks otherwise.
    providers = onnx_providers() if os.environ.get("NLI_PROVIDER") == "auto" else ["CPUExecutionProvider"]
    session = ort.InferenceSession(path, options, providers=providers)
    if session.get_providers()[0] == "MIGraphXExecutionProvider":
        from .model_batches import FixedShapeSession
        # One compiled shape (BATCH x MAX_TOKENS); padding rows and tokens are masked out.
        session = FixedShapeSession(session, batch=BATCH, lengths=(MAX_TOKENS,))
    inputs = {item.name for item in session.get_inputs()}
    return session, tokenizer, inputs, (order["ent"], order["neu"], order["con"])


def _classify(pairs):
    """Return [(entailment, neutral, contradiction)] for (premise, hypothesis) pairs."""
    import numpy as np

    if not pairs:
        return []
    session, tokenizer, inputs, (entail, neutral, contradict) = model()
    output = []
    for start in range(0, len(pairs), BATCH):
        batch = tokenizer.encode_batch(pairs[start:start + BATCH])
        feed = {"input_ids": np.array([item.ids for item in batch], dtype=np.int64),
                "attention_mask": np.array([item.attention_mask for item in batch], dtype=np.int64)}
        if "token_type_ids" in inputs:
            feed["token_type_ids"] = np.array([item.type_ids for item in batch], dtype=np.int64)
        logits = session.run(None, feed)[0]
        logits = np.exp(logits - logits.max(axis=1, keepdims=True))
        probabilities = logits / logits.sum(axis=1, keepdims=True)
        output.extend((float(row[entail]), float(row[neutral]), float(row[contradict])) for row in probabilities)
    return output


@lru_cache
def inference_queue():
    return Batches(_classify)


def classify(pairs):
    from .retrieval import record

    started = time.perf_counter()
    identity = ["nli-v1", os.environ.get("NLI_MODEL"), os.environ.get("NLI_FILE", DEFAULT_FILE),
                os.environ.get("NLI_MODEL_REVISION"), os.environ.get("NLI_PROVIDER", "cpu"), MAX_TOKENS]
    try:
        return local_cache(identity, pairs, inference_queue())
    finally:
        record("nli", time.perf_counter() - started, len(pairs))


def sentences(row, context=2):
    """Split a retrieved chunk into sentences, keeping offsets relative to the chunk text.

    Each sentence comes with the sentences before it as context: "reduced falls by 21%" only entails "reduced
    falls in older adults" when the model also reads "We recruited 120 older adults"."""
    text = row["text"]
    start = 0
    previous = []
    for end in [*sentence_ends(text), len(text)]:
        raw = text[start:end]
        piece = raw.strip()
        first = start + len(raw) - len(raw.lstrip())
        start = end
        if not piece:
            continue
        if 25 <= len(piece) <= 900:
            premise = " ".join([*previous[-context:], piece])[-1400:]
            yield first, first + len(piece), piece, premise
        previous.append(piece)


def premise_for(quote, chunk_text, context=400):
    """The quoted evidence with the text before it in its chunk, for the same reason as in sentences()."""
    position = chunk_text.find(quote) if chunk_text else -1
    if position < 0:
        return quote
    return (chunk_text[max(0, position - context):position] + quote)[-1600:]


def overlap(sentence, terms):
    words = set(sentence.casefold().split())
    return sum(term in words for term in terms)


def read(claim, rows, *, limit=40):
    """Score the most relevant sentences of the retrieved rows against the claim.

    Returns, for each row id, the strongest entailing and contradicting sentence with their probabilities."""
    if not enabled() or not rows:
        return {}
    terms = {word for word in claim.casefold().split() if len(word) > 3}
    candidates = [(row["id"], *item) for row in rows for item in sentences(row)]
    # Prefer sentences that share terms with the claim. The sort is stable, so when nothing overlaps (an English
    # source for a Portuguese claim) the retrieval order of the rows is kept.
    candidates.sort(key=lambda item: -overlap(item[3], terms))
    candidates = candidates[:limit]
    try:
        scores = classify([(premise, claim) for *_, premise in candidates])
    except Exception as error:
        LOG.warning("NLI failed type=%s", type(error).__name__)
        return {}
    found = {}
    for (row_id, first, last, sentence, _), (entail, _, contradict) in zip(candidates, scores):
        entry = found.setdefault(row_id, {"entails": None, "contradicts": None})
        for key, value in (("entails", entail), ("contradicts", contradict)):
            if value >= STRONG and (entry[key] is None or value > entry[key]["score"]):
                entry[key] = {"sentence": sentence, "score": round(value, 3), "start": first, "end": last}
    return {key: value for key, value in found.items() if value["entails"] or value["contradicts"]}


def evidence_agreement(claim, premises):
    """Score each quoted passage, with its context, against the claim; returns (max entailment, max contradiction)."""
    if not enabled() or not premises:
        return None
    try:
        scores = classify([(premise, claim) for premise in premises])
    except Exception as error:
        LOG.warning("NLI failed type=%s", type(error).__name__)
        return None
    return max(score[0] for score in scores), max(score[2] for score in scores)

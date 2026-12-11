import logging
import os
import re
import threading
import time
from collections import OrderedDict
import unicodedata
from hashlib import sha256
from functools import lru_cache, wraps
from contextvars import ContextVar

from .db import db, dump
from .llm import Paused

LOG = logging.getLogger(__name__)
QUERY_VECTORS = ContextVar("audit_query_vectors", default=None)

REFERENCES = re.compile(r"(?im)^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:references|referências(?: bibliográficas)?|bibliografia)\s*$")
HEADINGS = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:resumo|abstract|introdução|introduction|"
    r"metodologia|métodos|methods|materials and methods|resultados|results|discussão|discussion|"
    r"limitações|limitations|conclusão|conclusions?)\s*$"
)
TERMS = re.compile(r"\w{3,}", re.UNICODE)
COMMON_TERMS = set("""
    aos com como das dos ela ele eles elas essa esse esta este isso mais nas nos numa onde para pela pelo
    por que qual quais quando quanto sao seus suas sobre tambem tem todas todos uma voce
    about and are been being both did does for from had has have how its may more of only ours
    should than that the their them there these they this those was were what when where which while will with would your
""".split())
EMBEDDING = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-m3")
COLLECTION = "thesys_chunks_v1_" + sha256(EMBEDDING.encode()).hexdigest()[:10]


def tokenize(text):
    return list(dict.fromkeys(TERMS.findall(text.casefold())))


def search_terms(text):
    normalized = "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                         if not unicodedata.combining(char))
    terms = tokenize(normalized)
    return [term for term in terms if term not in COMMON_TERMS] or terms


def passage_windows(row, size):
    text = row["text"]
    if len(text) <= size:
        yield row
        return
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = max(text.rfind("\n", end - size // 6, end), text.rfind(" ", end - size // 6, end))
            if boundary > start:
                end = boundary + 1
        fragment = text[start:end]
        left = start + len(fragment) - len(fragment.lstrip())
        right = start + len(fragment.rstrip())
        if left < right:
            yield {**row, "text": text[left:right], "start": row["start"] + left, "end": row["start"] + right}
        if end == len(text):
            break
        overlap_start = end - size // 5
        boundary = text.find(" ", overlap_start, end)
        start = boundary + 1 if boundary >= 0 else overlap_start


def focused_passages(rows, terms, size, rerank):
    query_terms = set(terms)
    candidates = []
    for row in rows:
        windows = list(passage_windows(row, size))
        ranked = sorted(windows, key=lambda item: len(query_terms.intersection(search_terms(item["text"]))), reverse=True)
        if not ranked:
            continue
        candidates.append(ranked[0])
        if rerank and len(ranked) > 1:
            # With no shared terms, give the multilingual reranker another part of the passage.
            overlap = query_terms.intersection(search_terms(ranked[0]["text"]))
            candidates.append(ranked[1] if overlap else ranked[-1])
    return candidates


def references_page(pages):
    """The page where the reference list starts: the last references heading, if it is in the second half.

    A "Referências" line in a table of contents or a running header on an early page must not end indexing."""
    found = [index for index, page in enumerate(pages) if REFERENCES.search(page["text"])]
    if found and (len(pages) <= 2 or found[-1] >= len(pages) / 2):
        return found[-1]
    return None


def chunks(pages):
    section = "Corpo do documento"
    pages = list(pages)
    ending = references_page(pages)
    for position, page in enumerate(pages):
        text = page["text"]
        references = REFERENCES.search(text) if position == ending else None
        end = references.start() if references else len(text)
        breaks = [(0, section)]
        breaks.extend((heading.start(), heading.group().strip()) for heading in HEADINGS.finditer(text[:end]))
        for (start, section), (stop, _) in zip(breaks, breaks[1:] + [(end, "")]):
            matches = list(re.finditer(r"\w+|[^\w\s]", text[start:stop]))
            index = 0
            while index < len(matches):
                last = min(index + 650, len(matches))
                if last < len(matches):
                    lower = index + 500
                    for cursor in range(last - 1, lower, -1):
                        if "\n\n" in text[start + matches[cursor - 1].end():start + matches[cursor].start()]:
                            last = cursor
                            break
                left = start + matches[index].start()
                right = start + matches[last - 1].end()
                yield page["number"], section, left, right, text[left:right]
                if last == len(matches):
                    break
                index = last - 100
        if references:
            return


@lru_cache
def vector_client():
    from qdrant_client import QdrantClient
    return QdrantClient(os.environ["QDRANT_URL"], timeout=10, trust_env=False)


@lru_cache
def embedding():
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    conversions = {
        "BAAI/bge-m3": ("Xenova/bge-m3", PoolingType.CLS, 1024),
        "intfloat/multilingual-e5-small": ("Xenova/multilingual-e5-small", PoolingType.MEAN, 384),
    }
    if EMBEDDING in conversions:
        repository, pooling, dimensions = conversions[EMBEDDING]
        TextEmbedding.add_custom_model(
            model=EMBEDDING, pooling=pooling, normalization=True, sources=ModelSource(hf=repository),
            dim=dimensions, model_file="onnx/model_quantized.onnx", output_name="last_hidden_state",
        )
    return TextEmbedding(EMBEDDING, threads=2, cache_dir=os.environ.get("MODEL_CACHE"))


def index_vectors(project, document, rows, *, checkpoint=None):
    if not os.environ.get("QDRANT_URL") or not rows:
        return
    from qdrant_client import models
    client = vector_client()
    encoder = embedding()
    if not client.collection_exists(COLLECTION):
        client.create_collection(COLLECTION, vectors_config=models.VectorParams(
            size=encoder.get_embedding_size(EMBEDDING), distance=models.Distance.COSINE
        ))
    for start in range(0, len(rows), 16):
        if checkpoint:
            checkpoint()
        batch = rows[start:start + 16]
        texts = [row[-1] for row in batch]
        if EMBEDDING == "intfloat/multilingual-e5-small":
            texts = ["passage: " + text for text in texts]
        vectors = encoder.embed(texts, batch_size=2)
        points = [
            models.PointStruct(id=row[0], vector=vector.tolist(), payload={"project": project, "document": document})
            for row, vector in zip(batch, vectors)
        ]
        if checkpoint:
            checkpoint()
        client.upsert(COLLECTION, points, wait=True)


def clear_vectors(project, document=None):
    if not os.environ.get("QDRANT_URL"):
        return
    from qdrant_client import models
    client = vector_client()
    collections = [item.name for item in client.get_collections().collections if item.name.startswith("thesys_chunks_v1_")]
    for collection in collections:
        fields = {"project": project}
        if document:
            fields["document"] = document
        client.delete(collection, models.FilterSelector(filter=models.Filter(must=[
            models.FieldCondition(key=field, match=models.MatchValue(value=value))
            for field, value in fields.items()
        ])), wait=True)


def query_embedding_scope(func):
    @wraps(func)
    def scoped(*args, **kwargs):
        token = QUERY_VECTORS.set({})
        try:
            return func(*args, **kwargs)
        finally:
            QUERY_VECTORS.reset(token)
    return scoped


def query_vector(query):
    cache = QUERY_VECTORS.get()
    if cache is not None and query in cache:
        return cache[query]
    encoder = embedding()
    vectors = encoder.embed("query: " + query) if EMBEDDING == "intfloat/multilingual-e5-small" else encoder.query_embed(query)
    vector = next(iter(vectors)).tolist()
    if cache is not None:
        cache[query] = vector
    return vector


def semantic_ids(project, query, documents, limit):
    if not os.environ.get("QDRANT_URL"):
        return []
    from qdrant_client import models
    client = vector_client()
    if not client.collection_exists(COLLECTION):
        raise RuntimeError("Índice vetorial indisponível.")
    hits = client.query_points(COLLECTION, query=query_vector(query), limit=limit, query_filter=models.Filter(must=[
        models.FieldCondition(key="project", match=models.MatchValue(value=project)),
        models.FieldCondition(key="document", match=models.MatchAny(any=documents))
    ])).points
    return [str(hit.id) for hit in hits]


@lru_cache
def reranker():
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    return TextCrossEncoder(os.environ["RERANKER_MODEL"], threads=2, cache_dir=os.environ.get("MODEL_CACHE"))


# Cross-encoder scores are the most expensive step of an audit (about 0.3 s per passage on two CPU threads).
# The same query and passage are scored again in the expanded pass and in later claims; keep the scores.
_SCORES = OrderedDict()
# Per-thread timing of the expensive local steps, logged once per claim.
STATS = threading.local()


def record(name, seconds, count=0):
    totals = getattr(STATS, "totals", None)
    if totals is None:
        totals = STATS.totals = {}
    seconds_total, count_total = totals.get(name, (0.0, 0))
    totals[name] = (seconds_total + seconds, count_total + count)


def take_stats():
    totals = getattr(STATS, "totals", None) or {}
    STATS.totals = {}
    return {name: {"s": round(seconds, 2), "n": count} for name, (seconds, count) in totals.items()}

_SCORES_LOCK = threading.Lock()
SCORE_CACHE_SIZE = 20000


def rerank_scores(query, rows):
    keys = [(query, sha256(row["text"].encode()).hexdigest()) for row in rows]
    with _SCORES_LOCK:
        known = {key: _SCORES[key] for key in keys if key in _SCORES}
    missing = [(key, row) for key, row in zip(keys, rows) if key not in known]
    if missing:
        started = time.perf_counter()
        scores = reranker().rerank(query, [row["text"] for _, row in missing], batch_size=4)
        record("rerank", time.perf_counter() - started, len(missing))
        with _SCORES_LOCK:
            for (key, _), score in zip(missing, scores):
                known[key] = _SCORES[key] = float(score)
                _SCORES.move_to_end(key)
            while len(_SCORES) > SCORE_CACHE_SIZE:
                _SCORES.popitem(last=False)
    return [known[key] for key in keys]


def rerank_depth():
    try:
        return max(1, int(os.environ.get("RERANK_TOP", "12")))
    except ValueError:
        return 12


def retrieve(project, query, documents, candidate_limit=20, limit=7, *, allow_lexical_fallback=False, passage_size=None,
             rerank=True):
    terms = search_terms(query)[:40]
    if not terms or not documents:
        return []
    expression = " OR ".join(f'"{term}"' for term in terms)
    try:
        semantic = semantic_ids(project, query, documents, candidate_limit)
    except Exception as error:
        LOG.warning("Semantic retrieval failed project=%s type=%s", project, type(error).__name__)
        if not allow_lexical_fallback:
            raise Paused("Busca vetorial indisponível. O progresso foi preservado.") from None
        semantic = []
    with db() as conn:
        lexical = conn.execute("""
            SELECT lexical.id FROM lexical JOIN chunks c ON c.id=lexical.id
            JOIN pages p ON p.document=c.document AND p.number=c.page
            WHERE lexical MATCH ? AND lexical.project=? AND (?=0 OR p.review=0)
              AND c.document IN (SELECT value FROM json_each(?))
            ORDER BY bm25(lexical) LIMIT ?
        """, (expression, project, int(passage_size is not None), dump(documents), candidate_limit)).fetchall()
        ranked = {}
        for ids in ([row[0] for row in lexical], semantic):
            for index, item in enumerate(ids):
                ranked[item] = ranked.get(item, 0) + 1 / (60 + index)
        ids = sorted(ranked, key=ranked.get, reverse=True)[:candidate_limit]
        rows = conn.execute("""
            SELECT c.*, d.name, d.format, p.printed, p.review FROM chunks c JOIN documents d ON d.id=c.document
            JOIN pages p ON p.document=c.document AND p.number=c.page
            WHERE d.project=? AND d.status='ready' AND (?=0 OR p.review=0) AND c.id IN (SELECT value FROM json_each(?))
                  AND d.id IN (SELECT value FROM json_each(?))
        """, (project, int(passage_size is not None), dump(ids), dump(documents))).fetchall()
    by_id = {row["id"]: dict(row) for row in rows}
    ordered = [by_id[item] for item in ids if item in by_id]
    use_reranker = bool(os.environ.get("RERANKER_MODEL")) and rerank
    if passage_size is not None:
        ordered = focused_passages(ordered, terms, passage_size, use_reranker)
    if ordered and use_reranker:
        try:
            # Hybrid fusion already puts the relevant passages near the top: rerank only the head of the list
            # and keep the rest in fusion order after it.
            head, tail = ordered[:max(rerank_depth(), limit)], ordered[max(rerank_depth(), limit):]
            scores = rerank_scores(query, head)
            ordered = [{**row, "rerank_score": round(float(score), 4)}
                       for score, row in sorted(zip(scores, head), key=lambda pair: pair[0], reverse=True)] + tail
        except Exception as error:
            LOG.warning("Reranking failed project=%s type=%s", project, type(error).__name__)
            if not allow_lexical_fallback:
                raise Paused("O reranqueamento local está indisponível. O progresso foi preservado.") from None
    if passage_size is None:
        return ordered[:limit]
    selected = {}
    for row in ordered:
        selected.setdefault(row["id"], row)
        if len(selected) == limit:
            break
    return list(selected.values())


def document_chunks(project, documents):
    """Every chunk of the given ready documents, in reading order."""
    if not documents:
        return []
    with db() as conn:
        rows = conn.execute("""
            SELECT c.*, d.name, d.format, p.printed, p.review FROM chunks c JOIN documents d ON d.id=c.document
            JOIN pages p ON p.document=c.document AND p.number=c.page
            WHERE d.project=? AND d.status='ready' AND d.id IN (SELECT value FROM json_each(?))
            ORDER BY c.document, c.page, c.start
        """, (project, dump(documents))).fetchall()
    return [dict(row) for row in rows]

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
    r"limitações|limitations|conclusão|conclusions?|referencial teórico|literature review|"
    r"fundamentação teórica|dados e métodos|data and methods|resultados e discussão|results and discussion)\s*$"
)
NUMBERED_SECTION = re.compile(r"(?m)^[ \t]*\d{1,2}(?:\.\d{1,2})+\.?[ \t]+[^\n.!?]{3,100}$")
CONTENTS = re.compile(r"(?im)^[ \t]*(?:sumário|índice|table of contents|contents)[ \t]*$")
PORTUGUESE_SUFFIX = re.compile(r"(?:coes|cao|mentos?|dades?)$")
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


def lexical_expression(query):
    terms = search_terms(query)[:24]
    alternatives = [f'"{term}"' for term in terms]
    stems = {PORTUGUESE_SUFFIX.sub("", term) for term in terms}
    alternatives.extend(f'"{stem}"*' for stem in sorted(stems - set(terms)) if len(stem) >= 5)
    return " OR ".join(alternatives)


def bibliography_boundary(text):
    for match in REFERENCES.finditer(text):
        after = text[match.end():].lstrip("\n \t")
        if not re.match(r"^\d+\s*(?:\n|$)", after) and not (
                CONTENTS.search(text, 0, match.start()) and not re.search(r"(?m)^(?:\[\d+\]|\d+\.)\s+\S", after)):
            return match
    return None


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


def chunks(pages):
    section = "Corpo do documento"
    pages = list(pages)
    boundaries = [bibliography_boundary(page["text"]) for page in pages]
    ending = next((index for index in range(len(pages) - 1, -1, -1) if boundaries[index]), None)
    for position, page in enumerate(pages):
        text = page["text"]
        references = boundaries[position] if position == ending else None
        end = references.start() if references else len(text)
        breaks = [(0, section)]
        headings = {heading.start(): heading.group().strip() for pattern in (HEADINGS, NUMBERED_SECTION)
                    for heading in pattern.finditer(text[:end])}
        headings.update({heading["start"]: heading["title"] for heading in page.get("features", {}).get("headings", [])
                         if heading["start"] < end})
        breaks.extend(sorted(headings.items()))
        for (start, section), (stop, _) in zip(breaks, breaks[1:] + [(end, "")]):
            matches = list(re.finditer(r"\w+|[^\w\s]", text[start:stop]))
            index = 0
            while index < len(matches):
                last = min(index + 320, len(matches))
                if last < len(matches):
                    lower = index + 220
                    for cursor in range(last - 1, lower, -1):
                        if "\n\n" in text[start + matches[cursor - 1].end():start + matches[cursor].start()]:
                            last = cursor
                            break
                left = start + matches[index].start()
                right = start + matches[last - 1].end()
                yield page["number"], section, left, right, text[left:right]
                if last == len(matches):
                    break
                index = last - 55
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


def index_texts(rows, metadata, pages):
    paragraphs = {page["number"]: page for page in pages}
    for _, _, number, section, start, end, text in rows:
        page = paragraphs.get(number, {})
        previous = paragraphs.get(number - 1, {})
        following = paragraphs.get(number + 1, {})
        before = previous.get("text", "")[-320:] if start < 24 and not previous.get("review") else ""
        following_text = following.get("text", "")
        reference = bibliography_boundary(following_text)
        if reference:
            following_text = following_text[:reference.start()]
        after = following_text[:320] if end >= len(page.get("text", "")) - 24 and not following.get("review") else ""
        features = page.get("features", {})
        layout = [item["text"] for item in [*features.get("captions", []), *features.get("tables", [])]
                  if start - 300 < item["end"] and end + 300 > item["start"]]
        yield "\n".join(filter(None, (metadata.get("title"), metadata.get("authors"), section, before, text, after, *layout)))


def index_vectors(project, document, rows, *, checkpoint=None, texts=None):
    if not os.environ.get("QDRANT_URL") or not rows:
        return
    from qdrant_client import models
    client = vector_client()
    encoder = embedding()
    if not client.collection_exists(COLLECTION):
        client.create_collection(COLLECTION, vectors_config=models.VectorParams(
            size=encoder.get_embedding_size(EMBEDDING), distance=models.Distance.COSINE
        ))
    texts = texts if texts is not None else [row[-1] for row in rows]
    for start in range(0, len(rows), 16):
        if checkpoint:
            checkpoint()
        batch = rows[start:start + 16]
        batch_texts = texts[start:start + 16]
        if EMBEDDING == "intfloat/multilingual-e5-small":
            batch_texts = ["passage: " + text for text in batch_texts]
        vectors = encoder.embed(batch_texts, batch_size=2)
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


def diversify(rows, max_per_document=2):
    selected, overflow, seen = [], [], {}
    for row in rows:
        document = row["document"]
        count = seen.get(document, 0)
        (selected if count < max_per_document else overflow).append(row)
        seen[document] = count + 1
    return selected + overflow


def retrieve(project, query, documents, candidate_limit=20, limit=7, *, allow_lexical_fallback=False,
             passage_size=None, unrestricted=False, rerank=True):
    terms = search_terms(query)[:24]
    if not terms or not documents:
        return []
    expression = lexical_expression(query)
    try:
        semantic = semantic_ids(project, query, documents, candidate_limit)
    except Exception as error:
        LOG.warning("Semantic retrieval failed project=%s type=%s", project, type(error).__name__)
        if not allow_lexical_fallback:
            raise Paused("Busca vetorial indisponível. O progresso foi preservado.") from None
        semantic = []
    with db() as conn:
        lexical_query = """
            SELECT lexical.id, c.document, bm25(lexical) AS relevance FROM lexical JOIN chunks c ON c.id=lexical.id
            JOIN pages p ON p.document=c.document AND p.number=c.page
            WHERE lexical MATCH ? AND lexical.project=? AND (?=0 OR p.review=0)
              AND c.document IN (SELECT value FROM json_each(?))
        """
        if unrestricted:
            lexical_query = f"""
                WITH matches AS MATERIALIZED ({lexical_query}), ranked AS (
                    SELECT *, row_number() OVER (PARTITION BY document ORDER BY relevance,id) AS within_document
                    FROM matches
                )
                SELECT id FROM ranked ORDER BY (within_document-1)/2,relevance,id LIMIT ?
            """
        else:
            lexical_query += " ORDER BY relevance,lexical.id LIMIT ?"
        lexical = conn.execute(lexical_query,
                               (expression, project, int(passage_size is not None), dump(documents), candidate_limit)).fetchall()
        ranked = {}
        for ids, weight in (([row[0] for row in lexical], 1), (semantic, 1.6 if unrestricted else 1)):
            for index, item in enumerate(ids):
                ranked[item] = ranked.get(item, 0) + weight / (60 + index)
        ids = sorted(ranked, key=ranked.get, reverse=True)
        rows = conn.execute("""
            SELECT c.*, d.name, d.format, p.printed, p.review FROM chunks c JOIN documents d ON d.id=c.document
            JOIN pages p ON p.document=c.document AND p.number=c.page
            WHERE d.project=? AND d.status='ready' AND (?=0 OR p.review=0) AND c.id IN (SELECT value FROM json_each(?))
                  AND d.id IN (SELECT value FROM json_each(?))
        """, (project, int(passage_size is not None), dump(ids), dump(documents))).fetchall()
    by_id = {row["id"]: dict(row) for row in rows}
    ordered = [by_id[item] for item in ids if item in by_id]
    ordered = (diversify(ordered) if unrestricted else ordered)[:candidate_limit]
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
        return (diversify(ordered) if unrestricted else ordered)[:limit]
    selected = {}
    for row in ordered:
        selected.setdefault(row["id"], row)
    unique = list(selected.values())
    return (diversify(unique) if unrestricted else unique)[:limit]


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

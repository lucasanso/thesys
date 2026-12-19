import logging
import os
import re
import threading
import time
from collections import OrderedDict
import unicodedata
from hashlib import sha256
from functools import wraps
from contextvars import ContextVar

from .db import db, dump
from .llm import Paused
from . import telemetry
from .execution import CLAIM, CPU_COUNT, claim_profile, env_int, local_cache, save_terminal
from .loading import load_once
from .model_batches import Batches, fixed_shapes, onnx_providers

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
# ONNX file of the converted embedding model. The quantized default suits the CPU; fp16 suits a GPU.
# Another file gives other vectors, so it gets its own collection and the current index stays untouched.
EMBEDDING_FILE = os.environ.get("EMBEDDING_ONNX_FILE", "").strip() or "onnx/model_quantized.onnx"
EMBEDDING_KEY = EMBEDDING if EMBEDDING_FILE == "onnx/model_quantized.onnx" else EMBEDDING + "|" + EMBEDDING_FILE
COLLECTION = "thesys_chunks_v1_" + sha256(EMBEDDING_KEY.encode()).hexdigest()[:10]


def tokenize(text):
    return list(dict.fromkeys(TERMS.findall(text.casefold())))


def search_terms(text):
    normalized = "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                         if not unicodedata.combining(char))
    terms = tokenize(normalized)
    return [term for term in terms if term not in COMMON_TERMS] or terms


def informative_terms(terms):
    """O-08: the LEXICAL_TERMS (15) rarest terms of the query in the index (highest IDF), instead of the first 24.

    Frequent words dominate an OR query and bury the passage with the rare, specific terms. Terms absent from the
    index match nothing and are dropped (their stems are still tried). Falls back to the original order on error.
    """
    keep = env_int("LEXICAL_TERMS", 15, low=4, high=40)
    unique = list(dict.fromkeys(terms))
    if len(unique) <= keep:
        return unique
    try:
        with db() as conn:
            frequency = dict(conn.execute("SELECT term, doc FROM lexical_vocab WHERE term IN (SELECT value FROM json_each(?))",
                                          (dump(unique),)).fetchall())
    except Exception:
        return unique[:24]
    present = [term for term in unique if frequency.get(term)]
    return sorted(present, key=lambda term: (frequency[term], unique.index(term)))[:keep] or unique[:keep]


def lexical_expression(query):
    terms = search_terms(query)
    stems_from = terms[:24]
    terms = informative_terms(terms)
    alternatives = [f'"{term}"' for term in terms]
    stems = {PORTUGUESE_SUFFIX.sub("", term) for term in stems_from}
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


def reference_like(text):
    """Most lines of a reference list carry a year; prose, tables and appendices rarely do."""
    lines = [line for line in text.splitlines() if line.strip()]
    return bool(lines) and sum(bool(re.search(r"\b(?:19|20)\d{2}\b", line)) for line in lines) / len(lines) >= 0.15


# Text hygiene for passages. Chunks keep exact ranges of the extracted page (PDF highlighting needs them), so noise
# is removed by choosing the range and the model-facing text is made readable without changing positions.
COVER = re.compile(r"(?i)see discussions, stats,? and author profiles|researchgate\.net/publication|"
                   r"\bCITATIONS\s+\d+\s+READS\b|\bREADS\s+\d+\b[^\n]*\bauthors?\b")
BOILERPLATE = re.compile(
    r"(?i)^(?:page\s+\d+(?:\s+of\s+\d+)?|p[áa]gina\s+\d+(?:\s+de\s+\d+)?|\d{1,4}|[ivxlc]{1,6}|"
    r".{0,60}\bet al\.?(?:\s+page\s+\d+)?|(?:https?://|www\.)\S+|doi:?\s*10\.\S+|https?://doi\.org/\S+|"
    r".*(?:©|copyright|all rights reserved|creative commons|licen[cs]ed under|downloaded from|"
    r"contents lists available|journal homepage|author manuscript|published online|this article is protected).*|"
    r".{0,80}\b(?:vol\.?|volume)\s*\d+.{0,40}|.{0,80}\b\d{4}\s*[;,]\s*\d+\s*\(\d+\).{0,30})$")


def line_key(line):
    return re.sub(r"\d+", "#", line.strip().casefold())


def running_lines(pages):
    """Lines repeated at the top or bottom of several pages: journal headers, author footers, page numbers."""
    counts = {}
    for page in pages:
        lines = [line for line in page["text"].splitlines() if line.strip()]
        for line in {line_key(line) for line in lines[:4] + lines[-4:]}:
            counts[line] = counts.get(line, 0) + 1
    least = max(3, len(pages) // 3)
    # On sparse pages the first and last four lines also contain the body.
    return {line for line, count in counts.items() if count >= least and len(line) <= 100
            and len(line.split()) <= 12 and not re.search(r"[.!?]$", line)}


def is_noise_line(line, running):
    stripped = line.strip()
    return not stripped or line_key(stripped) in running or bool(BOILERPLATE.match(stripped))


def trimmed_range(text, start, end, running):
    """Moves start past leading noise lines and end before trailing ones (positions stay in the original text)."""
    while start < end:
        stop = text.find("\n", start, end)
        stop = end if stop < 0 else stop
        if not is_noise_line(text[start:stop], running):
            break
        start = stop + 1
    while end > start:
        newline = text.rfind("\n", start, end)
        if not is_noise_line(text[newline + 1 if newline >= 0 else start:end], running):
            break
        end = newline if newline >= 0 else start
    return start, end


def worth_indexing(text):
    """Keep short prose, including OCR, snippets and continuations across pages."""
    words = re.findall(r"[^\W\d_]{2,}", text)
    letters = sum(map(len, words))
    return letters >= 120 or (len(words) >= 3 and letters >= 10 and letters >= len(text) * .35)


def readable(text):
    """Joins words split at the end of a line and lines of the same paragraph; paragraph breaks stay."""
    text = re.sub(r"(?<=[^\W\d_])[-\u00ad][^\S\n]*\n[^\S\n]*(?=[^\W\d_])", "", text)
    text = re.sub(r"[^\S\n]*(?<!\n)\n(?!\n)[^\S\n]*", " ", text)
    return re.sub(r"[^\S\n]{2,}", " ", text).strip()


def chunks(pages):
    section = "Corpo do documento"
    pages = list(pages)
    running = running_lines(pages)
    boundaries = [bibliography_boundary(page["text"]) for page in pages]
    ending = next((index for index in range(len(pages) - 1, -1, -1) if boundaries[index]), None)
    in_references = False
    for position, page in enumerate(pages):
        text = page["text"]
        if position < 2 and COVER.search(text[:3000]):
            continue  # repository cover page (ResearchGate): no content of the article
        if in_references:
            if reference_like(text):
                continue
            # Prose after the reference list (appendix, supplementary material): index it again.
            in_references, section = False, "Material após as referências"
        references = boundaries[position] if position == ending else None
        end = references.start() if references else len(text)
        breaks = [(0, section)]
        headings = {heading.start(): heading.group().strip() for pattern in (HEADINGS, NUMBERED_SECTION)
                    for heading in pattern.finditer(text[:end])}
        headings.update({heading["start"]: heading["title"] for heading in page.get("features", {}).get("headings", [])
                         if heading["start"] < end and re.search(r"[^\W\d_]{3,}", heading["title"])
                         and len(heading["title"]) <= 90})
        # A short contents page can otherwise be split into one-word sections.
        if len(text) >= 250 or not CONTENTS.search(text):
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
                left, right = trimmed_range(text, left, right, running)
                if right > left and worth_indexing(text[left:right]):
                    yield page["number"], section, left, right, text[left:right]
                if last == len(matches):
                    break
                index = last - 55
        if references:
            in_references = True


@load_once
def vector_client():
    from qdrant_client import QdrantClient
    return QdrantClient(os.environ["QDRANT_URL"], timeout=10, trust_env=False)


def shared_threads():
    """The embedding and reranking models are single instances fed by one batch queue for every concurrent claim,
    so they get all CPUs instead of the per-claim share that onnx_threads gives."""
    return env_int("MODEL_THREADS", CPU_COUNT, high=CPU_COUNT)


@load_once
def embedding():
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    conversions = {
        "BAAI/bge-m3": ("Xenova/bge-m3", PoolingType.CLS, 1024),
        "intfloat/multilingual-e5-small": ("Xenova/multilingual-e5-small", PoolingType.MEAN, 384),
    }
    if EMBEDDING in conversions:
        repository, pooling, dimensions = conversions[EMBEDDING]
        try:
            TextEmbedding.add_custom_model(
                model=EMBEDDING, pooling=pooling, normalization=True, sources=ModelSource(hf=repository),
                dim=dimensions, model_file=EMBEDDING_FILE, output_name="last_hidden_state",
            )
        except ValueError:
            # Two threads may load the model at once; the second registration is harmless.
            pass
    return fixed_shapes(TextEmbedding(EMBEDDING, threads=shared_threads(), cache_dir=os.environ.get("MODEL_CACHE"), providers=onnx_providers()))


def index_summary(conn, project, document, metadata, pages):
    text = "\n".join(page["text"] for page in pages[:4] if not page["review"])
    abstract = re.search(r"(?ims)^\s*(?:abstract|resumo|resumen)\b[ :]*\s*(.{80,2200}?)(?=\n\s*\n|\Z)", text)
    summary = "\n".join(filter(None, (metadata.get("title"), metadata.get("authors"),
                                      abstract[1] if abstract else text[:2200])))
    conn.execute("DELETE FROM article_summaries WHERE project=? AND document=?", (project, document))
    if summary:
        conn.execute("INSERT INTO article_summaries VALUES (?,?,?)", (document, project, summary))


def summary_ranking(conn, project, query, documents, size):
    count = conn.execute("""SELECT count(*) FROM article_summaries s JOIN documents d ON d.id=s.document
                            WHERE s.project=? AND d.project=? AND d.status='ready'
                            AND s.document IN (SELECT value FROM json_each(?))""",
                         (project, project, dump(documents))).fetchone()[0]
    if count < len(documents):
        return None
    rows = conn.execute("""SELECT s.document FROM article_summaries s JOIN documents d ON d.id=s.document
                           WHERE article_summaries MATCH ? AND s.project=? AND d.project=? AND d.status='ready'
                           AND s.document IN (SELECT value FROM json_each(?))
                           ORDER BY bm25(article_summaries),s.document LIMIT ?""",
                        (lexical_expression(query), project, project, dump(documents), size)).fetchall()
    return [row[0] for row in rows]


def passage_ranking(conn, project, query, documents, size):
    """Articles ordered by their best BM25 passage, so the body of the article counts and not only the abstract."""
    rows = conn.execute("""
        WITH matches AS MATERIALIZED (
            SELECT c.document AS document, bm25(lexical) AS relevance FROM lexical JOIN chunks c ON c.id=lexical.id
            WHERE lexical MATCH ? AND lexical.project=? AND c.document IN (SELECT value FROM json_each(?)))
        SELECT document FROM matches GROUP BY document ORDER BY min(relevance), document LIMIT ?
    """, (lexical_expression(query), project, dump(documents), size)).fetchall()
    return [row[0] for row in rows]


def shortlist(project, query, documents):
    size = env_int("ARTICLE_SHORTLIST", 8, low=5, high=40)
    if len(documents) <= size:
        return documents
    with db() as conn:
        if os.environ.get("RAG_SHORTLIST_SOURCE", "trechos") == "resumos":
            lexical = summary_ranking(conn, project, query, documents, size)
            if lexical is None:
                return documents
        else:
            # The summary index missed the source article of 40% to 75% of the claims (docs 4.2); the best passage of
            # each article finds 95% to 100% of them among the first 12 with the translated query.
            lexical = passage_ranking(conn, project, query, documents, size)
    # O-03, stage 1 by article: the lexical ranking fused by reciprocal rank with the articles that hold the best
    # vector hits (aggregated per article), so a claim worded differently from the article still finds it.
    try:
        hits = semantic_hits(project, query, documents, size * 6)
        with db() as conn:
            owners = dict(conn.execute("SELECT id, document FROM chunks WHERE id IN (SELECT value FROM json_each(?))",
                                       (dump([key for key, _ in hits]),)).fetchall())
        vector = list(dict.fromkeys(owners[key] for key, _ in hits if key in owners))
    except Exception:
        vector = []
    scores = {}
    for ranking in (lexical, vector):
        for position, document in enumerate(ranking):
            scores[document] = scores.get(document, 0.) + 1 / (60 + position)
    fused = sorted(scores, key=lambda document: -scores[document])[:size]
    return fused if len(fused) >= 5 else documents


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
        fields = (metadata.get("title"), metadata.get("authors"), section, before, text, after, *layout)
        yield readable("\n\n".join(filter(None, fields)))


def index_batch():
    """Passages per embedding call while indexing. On MIGraphX every call is padded to the compiled batch
    (MIGRAPHX_BATCH), so smaller calls waste the GPU: 2 passages used a quarter of it. On CPU 2 keeps memory low."""
    from .model_batches import onnx_providers
    if onnx_providers()[0] == "MIGraphXExecutionProvider":
        return env_int("MIGRAPHX_BATCH", 8, low=1, high=64)
    return env_int("INDEX_EMBED_BATCH", 2, low=1, high=64)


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
        batch_texts = fit_token_budget(encoder, batch, batch_texts)
        if EMBEDDING == "intfloat/multilingual-e5-small":
            batch_texts = ["passage: " + text for text in batch_texts]
        if os.environ.get("WORKER_SHARED_MODELS") == "1" and EMBEDDING != "intfloat/multilingual-e5-small":
            # The same thread that embeds the questions: on MIGraphX a new thread loads the compiled model again.
            vectors = embed_queue()(batch_texts)
        else:
            vectors = [vector.tolist() for vector in encoder.embed(batch_texts, batch_size=index_batch())]
        points = [
            models.PointStruct(id=row[0], vector=vector, payload={"project": project, "document": document})
            for row, vector in zip(batch, vectors)
        ]
        if checkpoint:
            checkpoint()
        client.upsert(COLLECTION, points, wait=True)


def fit_token_budget(encoder, rows, texts):
    """On the GPU the model sees at most a fixed number of tokens and cuts the rest. When the context added
    around a passage pushes it over that budget, drop the context first so the passage itself stays whole."""
    from .model_batches import token_budget
    budget = token_budget()
    if not budget:
        return texts
    tokenizer = encoder.model.tokenizer
    fitted = []
    for row, text in zip(rows, texts):
        if len(tokenizer.encode(text).ids) > budget:
            section, passage = row[3], readable(row[-1])
            shorter = "\n".join(filter(None, (section, passage)))
            text = shorter if len(tokenizer.encode(shorter).ids) <= budget else passage
        fitted.append(text)
    return fitted


def clear_vectors(project, document=None, *, current_only=False):
    """Delete a project's or document's vectors. By default from every Thesys collection, so a deleted
    document leaves nothing behind; reindexing passes current_only and leaves the other collections alone."""
    if not os.environ.get("QDRANT_URL"):
        return
    from qdrant_client import models
    client = vector_client()
    collections = [item.name for item in client.get_collections().collections if item.name.startswith("thesys_chunks_v1_")]
    if current_only:
        collections = [name for name in collections if name == COLLECTION]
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


@load_once
def embed_queue():
    def embed(queries):
        encoder = embedding()
        vectors = (encoder.embed(["query: " + query for query in queries], batch_size=8)
                   if EMBEDDING == "intfloat/multilingual-e5-small" else encoder.query_embed(queries, batch_size=8))
        return [vector.tolist() for vector in vectors]
    return Batches(embed)


@telemetry.timed("embedding_consulta")
def query_vector(query):
    cache = QUERY_VECTORS.get()
    if cache is not None and query in cache:
        return cache[query]
    identity = ["embedding-v1", EMBEDDING_KEY, os.environ.get("EMBEDDING_MODEL_REVISION"), onnx_providers()]
    vector = local_cache(identity, [query], embed_queue())[0]
    if cache is not None:
        cache[query] = vector
    return vector


def semantic_ids(project, query, documents, limit):
    return [key for key, _ in semantic_hits(project, query, documents, limit)]


def semantic_hits(project, query, documents, limit):
    """Chunk ids with their cosine similarity to the query, best first."""
    if not os.environ.get("QDRANT_URL"):
        return []
    from qdrant_client import models
    client = vector_client()
    if not client.collection_exists(COLLECTION):
        raise RuntimeError("Índice vetorial indisponível.")
    started = time.perf_counter()
    hits = client.query_points(COLLECTION, query=query_vector(query), limit=limit, query_filter=models.Filter(must=[
        models.FieldCondition(key="project", match=models.MatchValue(value=project)),
        models.FieldCondition(key="document", match=models.MatchAny(any=documents))
    ])).points
    telemetry.record("qdrant", time.perf_counter() - started)
    return [(str(hit.id), float(hit.score)) for hit in hits]


@load_once
def reranker():
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    from fastembed.common.model_description import ModelSource
    if os.environ["RERANKER_MODEL"] == "BAAI/bge-reranker-v2-m3-fp16":
        if not any(m.model == "BAAI/bge-reranker-v2-m3-fp16" for m in TextCrossEncoder._list_supported_models()):
            TextCrossEncoder.add_custom_model("BAAI/bge-reranker-v2-m3-fp16",
                                              ModelSource(hf="onnx-community/bge-reranker-v2-m3-ONNX"), model_file="onnx/model_fp16.onnx")
    return fixed_shapes(TextCrossEncoder(os.environ["RERANKER_MODEL"], threads=shared_threads(), cache_dir=os.environ.get("MODEL_CACHE"), providers=onnx_providers()))


# Cross-encoder scores are the most expensive step of an audit (about 0.3 s per passage on two CPU threads).
# The same query and passage are scored again in the expanded pass and in later claims; keep the scores.
_SCORES = OrderedDict()
# Per-thread timing of the expensive local steps, logged once per claim.
STATS = threading.local()


def record(name, seconds, count=0):
    telemetry.record(name, seconds, count)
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


@load_once
def rerank_queue():
    def score(items):
        groups = {}
        for index, (query, passage) in enumerate(items):
            groups.setdefault(query, []).append((index, passage))
        values = [None] * len(items)
        for query, group in groups.items():
            scores = reranker().rerank(query, [passage for _, passage in group], batch_size=8)
            for (index, _), result in zip(group, scores):
                values[index] = float(result)
        if any(value is None for value in values):
            raise ValueError("O reranqueador devolveu um lote incompleto.")
        return values
    return Batches(score)


def rerank_scores(query, rows):
    keys = [(query, sha256(row["text"].encode()).hexdigest()) for row in rows]
    with _SCORES_LOCK:
        known = {key: _SCORES[key] for key in keys if key in _SCORES}
    missing = {key: row for key, row in zip(keys, rows) if key not in known}
    if missing:
        started = time.perf_counter()
        model = os.environ.get("RERANKER_MODEL")
        if model:
            identity = ["rerank-v1", model, os.environ.get("RERANKER_MODEL_REVISION"), onnx_providers()]
            scores = local_cache(identity, [(query, readable(row["text"])) for row in missing.values()], rerank_queue())
        else:
            scores = reranker().rerank(query, [readable(row["text"]) for row in missing.values()], batch_size=4)
        with _SCORES_LOCK:
            for key, score in zip(missing, scores):
                known[key] = _SCORES[key] = float(score)
                _SCORES.move_to_end(key)
            while len(_SCORES) > SCORE_CACHE_SIZE:
                _SCORES.popitem(last=False)
        record("rerank", time.perf_counter() - started, len(missing))
    return [known[key] for key in keys]


def rerank_depth():
    try:
        value = max(1, int(os.environ.get("RERANK_TOP", "12")))
        return min(8, value) if claim_profile() == "rapido" else value
    except ValueError:
        return 12


def fusion_weights(unrestricted):
    """Weights of the BM25 and vector rankings in the reciprocal-rank fusion.

    Equal by default: with the translated query BM25 is the strongest channel on the thesis library (source article
    first in 75% of the claims, against 38% to 50% for bge-m3), and the 1.6 vector weight left the source passage
    out of the reranker input in 1 of 5 uncited claims (docs 4.2, variant V4)."""
    def weight(name, default):
        try:
            return max(0., float(os.environ.get(name, default)))
        except ValueError:
            return default
    return weight("RAG_LEXICAL_WEIGHT", 1.), weight("RAG_SEMANTIC_WEIGHT", 1.)


def diversify(rows, max_per_document=None):
    if max_per_document is None:
        max_per_document = env_int("RAG_PER_DOCUMENT", 2, low=1, high=12)
    selected, overflow, seen = [], [], {}
    for row in rows:
        document = row["document"]
        count = seen.get(document, 0)
        (selected if count < max_per_document else overflow).append(row)
        seen[document] = count + 1
    return selected + overflow


def check_local_search_failures():
    context = CLAIM.get()
    if context is None:
        return
    audit, claim, _, _ = context
    now = time.time()
    with db() as conn:
        save_terminal(conn, audit, claim, "busca_local", "fallback_lexical", None)
        count = conn.execute("""SELECT count(*) FROM claim_steps WHERE audit=? AND step='busca_local'
                                AND status='fallback_lexical' AND updated >= ?""", (audit, now - 60)).fetchone()[0]
    if count >= env_int("LOCAL_RETRIEVAL_FAILURES", 8):
        raise Paused("A busca local apresentou falhas repetidas. Verifique o Qdrant e os modelos locais antes de retomar.")


def retrieve(project, query, documents, candidate_limit=20, limit=7, *, allow_lexical_fallback=False,
             passage_size=None, unrestricted=False, rerank=True, use_shortlist=True, rerank_top=None):
    terms = search_terms(query)[:24]
    if not terms or not documents:
        return []
    expression = lexical_expression(query)
    original = documents
    if use_shortlist and unrestricted and (claim_profile() == "rapido" or os.environ.get("RAG_ARTICLE_SHORTLIST") == "1"):
        with telemetry.measure("indice_resumos"):
            documents = shortlist(project, query, documents)
    degraded = False
    try:
        semantic = semantic_ids(project, query, documents, candidate_limit)
    except Exception as error:
        LOG.warning("Semantic retrieval failed project=%s type=%s", project, type(error).__name__)
        if not allow_lexical_fallback:
            raise Paused("Busca vetorial indisponível. O progresso foi preservado.") from None
        semantic = []
        degraded = True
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
        with telemetry.measure("bm25"):
            lexical = conn.execute(lexical_query,
                                   (expression, project, int(passage_size is not None), dump(documents), candidate_limit)).fetchall()
        ranked = {}
        lexical_weight, semantic_weight = fusion_weights(unrestricted)
        for ids, weight in (([row[0] for row in lexical], lexical_weight), (semantic, semantic_weight)):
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
    if not ordered and len(documents) < len(original):
        return retrieve(project, query, original, candidate_limit, limit, allow_lexical_fallback=allow_lexical_fallback,
                        passage_size=passage_size, unrestricted=True, rerank=rerank, use_shortlist=False,
                        rerank_top=rerank_top)
    ordered = (diversify(ordered) if unrestricted else ordered)[:candidate_limit]
    use_reranker = bool(os.environ.get("RERANKER_MODEL")) and rerank
    if passage_size is not None:
        ordered = focused_passages(ordered, terms, passage_size, use_reranker)
    if ordered and use_reranker:
        try:
            # Hybrid fusion already puts the relevant passages near the top: rerank only the head of the list
            # and keep the rest in fusion order after it.
            depth = max(rerank_top or rerank_depth(), limit)
            head, tail = ordered[:depth], ordered[depth:]
            scores = rerank_scores(query, head)
            ordered = [{**row, "rerank_score": round(float(score), 4)}
                       for score, row in sorted(zip(scores, head), key=lambda pair: pair[0], reverse=True)] + tail
        except Exception as error:
            LOG.warning("Reranking failed project=%s type=%s", project, type(error).__name__)
            if not allow_lexical_fallback:
                raise Paused("O reranqueamento local está indisponível. O progresso foi preservado.") from None
            if semantic and lexical:
                lexical_order = [by_id[row[0]] for row in lexical if row[0] in by_id]
                ordered = focused_passages(lexical_order, terms, passage_size, False) if passage_size else lexical_order
            degraded = True
    if degraded:
        check_local_search_failures()
        ordered = [{**row, "retrieval_fallback": "lexical"} for row in ordered]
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


def prewarm():
    """Load and run both models once so the first question does not pay the GPU load (10 to 40 s)."""
    from .model_batches import token_budget
    if os.environ.get("PREWARM_MODELS", "1" if token_budget() else "0") != "1":
        return None

    def warm():
        started = time.perf_counter()
        try:
            # Go through the same queues the requests use: each queue runs its model in its own thread, and on
            # MIGraphX the first run in a new thread reloads the compiled program (~20 s).
            from . import nli
            for round_ in range(5):
                steps = {}
                for label, run in (("embedding", lambda: embed_queue()([f"aquecimento dos modelos {round_}"])),
                                   ("rerank", lambda: rerank_queue()([(f"aquecimento {round_}", f"texto {i}") for i in range(12)])),
                                   ("nli", lambda: nli.enabled() and nli.inference_queue()([("O treino aumentou a força.",
                                                                                            f"A força aumentou {round_}.")]))):
                    began = time.perf_counter()
                    run()
                    steps[label] = round(time.perf_counter() - began, 1)
                LOG.info("Aquecimento passada %d: %s", round_ + 1, steps)
                if max(steps.values()) < 1.5:
                    break
            LOG.info("Modelos aquecidos em %.1f s", time.perf_counter() - started)
        except Exception as error:
            LOG.warning("Falha ao aquecer os modelos type=%s", type(error).__name__)

    thread = threading.Thread(target=warm, name="prewarm", daemon=True)
    thread.start()
    return thread

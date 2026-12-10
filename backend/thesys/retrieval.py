import logging
import os
import re
from hashlib import sha256
from functools import lru_cache

from .db import db, dump
from .llm import Paused

LOG = logging.getLogger(__name__)

REFERENCES = re.compile(r"(?im)^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:references|referências(?: bibliográficas)?|bibliografia)\s*$")
HEADINGS = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:resumo|abstract|introdução|introduction|"
    r"metodologia|métodos|methods|materials and methods|resultados|results|discussão|discussion|"
    r"limitações|limitations|conclusão|conclusions?)\s*$"
)
TERMS = re.compile(r"\w{3,}", re.UNICODE)
EMBEDDING = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-m3")
COLLECTION = "thesys_chunks_v1_" + sha256(EMBEDDING.encode()).hexdigest()[:10]


def tokenize(text):
    return list(dict.fromkeys(TERMS.findall(text.casefold())))


def chunks(pages):
    section = "Corpo do documento"
    for page in pages:
        text = page["text"]
        references = REFERENCES.search(text)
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


def semantic_ids(project, query, documents, limit):
    if not os.environ.get("QDRANT_URL"):
        return []
    from qdrant_client import models
    client = vector_client()
    if not client.collection_exists(COLLECTION):
        raise RuntimeError("Índice vetorial indisponível.")
    encoder = embedding()
    vectors = encoder.embed("query: " + query) if EMBEDDING == "intfloat/multilingual-e5-small" else encoder.query_embed(query)
    vector = next(iter(vectors)).tolist()
    hits = client.query_points(COLLECTION, query=vector, limit=limit, query_filter=models.Filter(must=[
        models.FieldCondition(key="project", match=models.MatchValue(value=project)),
        models.FieldCondition(key="document", match=models.MatchAny(any=documents))
    ])).points
    return [str(hit.id) for hit in hits]


@lru_cache
def reranker():
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    return TextCrossEncoder(os.environ["RERANKER_MODEL"], threads=2, cache_dir=os.environ.get("MODEL_CACHE"))


def retrieve(project, query, documents, candidate_limit=20, limit=7, *, allow_lexical_fallback=False):
    terms = tokenize(query)[:40]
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
            WHERE lexical MATCH ? AND lexical.project=? AND c.document IN (SELECT value FROM json_each(?))
            ORDER BY bm25(lexical) LIMIT ?
        """, (expression, project, dump(documents), candidate_limit)).fetchall()
        ranked = {}
        for ids in ([row[0] for row in lexical], semantic):
            for index, item in enumerate(ids):
                ranked[item] = ranked.get(item, 0) + 1 / (60 + index)
        ids = sorted(ranked, key=ranked.get, reverse=True)[:candidate_limit]
        rows = conn.execute("""
            SELECT c.*, d.name, d.format, p.printed, p.review FROM chunks c JOIN documents d ON d.id=c.document
            JOIN pages p ON p.document=c.document AND p.number=c.page
            WHERE d.project=? AND d.status='ready' AND c.id IN (SELECT value FROM json_each(?))
                  AND d.id IN (SELECT value FROM json_each(?))
        """, (project, dump(ids), dump(documents))).fetchall()
    by_id = {row["id"]: dict(row) for row in rows}
    ordered = [by_id[item] for item in ids if item in by_id]
    if ordered and os.environ.get("RERANKER_MODEL"):
        try:
            scores = reranker().rerank(query, [row["text"] for row in ordered], batch_size=4)
            ordered = [row for _, row in sorted(zip(scores, ordered), key=lambda pair: pair[0], reverse=True)]
        except Exception as error:
            LOG.warning("Reranking failed project=%s type=%s", project, type(error).__name__)
            if not allow_lexical_fallback:
                raise Paused("O reranqueamento local está indisponível. O progresso foi preservado.") from None
    return ordered[:limit]

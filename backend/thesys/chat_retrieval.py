"""Retrieve project knowledge and select conversation material independently."""
import json
import math
import os
import re

from .citations import author_mention, citation_markers, mentioned_sources, resolve_sources
from .db import db, document_pages, dump
from .evidence import normalize
from .judgment import inference_threshold, merge
from .library import CHAT_KNOWLEDGE_KIND_SQL
from .retrieval import chunks, rerank_scores, retrieve, search_terms, semantic_hits
from .segmentation import excerpt_spans, split_thesis

INTENTS = {
    "mostrar_trechos": r"\b(?:mostre|encontre|cite|exiba|show|quote)\b(?:(?!\bartigos\b).)*\b(?:trechos|passagens|citacoes|excerpts|passages|quotes)\b",
    "revisar_forma": r"\b(?:corrij\w* (?:a )?(?:gramatica|ortografia|pontuacao)|revis\w* (?:a )?(?:gramatica|ortografia|pontuacao)|"
                     r"mais concis\w*|simplifique a redacao|fix (?:the )?(?:grammar|spelling)|make (?:it|this) more concise)\b",
    "revisar_material": r"\b(?:revis\w*|confir\w*|verifi\w*|analis\w*|corrij\w*|esta corret\w*|esta cert\w*|"
                        r"melhor\w*|check|review|is (?:this|it) correct)\b",
    "listar_fontes": r"\b(?:que artigos\b|(?:quais|liste|mostre|indique|indicar|sugira|sugerir|recomende|recomendar|proponha|propor|preciso de)\b.*\b(?:artigos|teses|publicacoes|estudos|referencias|fontes)|"
                     r"which (?:papers|articles|studies)|list (?:sources|papers))\b",
    "comparar": r"\b(?:compar\w*|diferenc\w*|contrast\w*)\b",
    "redigir": r"\b(?:redij\w*|escrev\w*|reescrev\w*|sugira|write|rewrite|draft)\b",
}
FORM_FACTS = re.compile(r"\b(?:verifi\w*|confir\w*|fatos|corret\w* (?:os )?dados|esta corret\w*|evidencia\w*|check (?:the )?facts)\b")
FOLLOW_UP = re.compile(r"^(?:e\b|entao\b|e quanto\b|and\b|what about\b)|\b(?:isso|esse|essa|esses|essas|"
                       r"o mesmo|a mesma|o (?:primeiro|segundo|terceiro) paragrafo|nesse caso|that|these|it)\b")
REPHRASE = re.compile(r"\b(?:continue|refaca|repita|reformule|resuma|simplifique|explique melhor|mais detalhes|"
                      r"em (?:uma|poucas|duas) (?:frases?|palavras|linhas?)|elaborate|simplify|summari[sz]e)\b")
COUNT = re.compile(r"\b(?:quantos|quantas|numero de|how many)\b.{0,25}\b(?:artigos|documentos|estudos|fontes|articles|papers|documents)\b"
                   r".{0,20}\b(?:biblioteca|library)\b[ ?.!]*$")
QUERY_NOISE = set(search_terms(
    "qual quais quais que aquilo sobre fale diga mostre encontre exiba cite explique descreva escrever "
    "redigir compare comparacao diferenca estudo estudos artigo artigos fonte fontes passagem passagens trechos "
    "ensine poderia posso ajude defina conceito lista liste titulos referencias pesquisa bibliografia trabalho bibliotecas "
    "revisar revise confira confirme analise revisao sugira sugestao escreva reescreva paragrafo segundo "
    "texto material correto certa certo dados pergunta sobre deste assess discuss please show explain what "
    "resuma resumo frase frases palavras detalhes continue simplifique reformule ajuda ajudar tese teses "
    "biblioteca encontraram encontrou sustentam which define term themes tell quote excerpts papers study studies write draft example"
))
PARAGRAPH = re.compile(r"\b(?:(primeir[oa]|segund[oa]|terceir[oa]|quart[oa]|quint[oa]) (?:paragrafo|frase)|"
                       r"(paragrafo|frase|pagina)\s+(\d+))\b")
ORDINALS = {"primeir": 1, "segund": 2, "terceir": 3, "quart": 4, "quint": 5}


def intent_for(question, has_material):
    text = normalize(question)
    for intent, pattern in INTENTS.items():
        if intent == "revisar_forma" and (not has_material or FORM_FACTS.search(text)):
            continue
        if intent == "revisar_material" and not has_material:
            continue
        if re.search(pattern, text):
            return intent
    return "explicar"


def query_terms(text):
    return set(search_terms(text)) - QUERY_NOISE


WORKS = r"(?:artigos?|estudos?|trechos?|passagens|refer[eê]ncias|fontes|documentos|articles|papers|studies|excerpts|passages|references|sources)"
REQUEST = re.compile("".join((
    r"^\s*(?:(?:por favor|please)[, ]+)?(?:me )?(?:",
    r"(?:sugira|sugere|recomende|recomenda|indique|indica|proponha|liste|mostre|encontre|cite|exiba|busque|preciso de|quero|"
    r"suggest|recommend|list|show|find|quote)(?:[- ]me)?",
    r"|o que|what (?:do|does)|quais|que|which|what",
    r")\s+(?:[^\s:.,?]+\s+){0,4}?", WORKS, r"\b[^:.?]{0,45}?\b",
    r"(?:(?:sobre|acerca de|a respeito de|about|on)\b|(?:sustent\w+|apoi\w+|support\w*)"
    r"(?:\s+(?:a|esta|essa|this|the)\s+(?:afirma[cç][aã]o|frase|claim|sentence))?)\s*:?\s+")), re.I)


def topic_text(question):
    """The subject of a request. Its other words ("suggest articles") match any paper that describes a literature search."""
    frame = REQUEST.match(question)
    subject = question[frame.end():].strip() if frame else ""
    return subject if query_terms(subject) else question


REFERENCE_SIGN = re.compile(r"https?://|\bdoi\b|\b(?:19|20)\d\d;\s?\d+|\baccessed\b|\bet al\.\s+[A-Z]", re.I)


def reference_list(text):
    return len(REFERENCE_SIGN.findall(text)) >= 4


def query_text(question, history):
    text = normalize(question)
    if not history or not (FOLLOW_UP.search(text) or REPHRASE.search(text)) or len(query_terms(question)) > 2:
        return topic_text(question)
    context = []
    for turn in reversed(history[-3:]):
        previous = turn["question"]
        if previous != question and query_terms(previous):
            context.append(previous[:350])
        if not (FOLLOW_UP.search(normalize(previous)) or REPHRASE.search(normalize(previous))):
            break
    return "\n".join([question, *context])


def documents_for(project, ids):
    with db() as conn:
        rows = conn.execute(f"""SELECT id,name,kind,format,metadata FROM documents WHERE project=? AND chat_session IS NULL
                               AND status='ready' AND kind IN {CHAT_KNOWLEDGE_KIND_SQL}
                               AND id IN (SELECT value FROM json_each(?))""", (project, dump(ids))).fetchall()
    return {row["id"]: {**dict(row), "metadata": json.loads(row["metadata"])} for row in rows}


def material_id_list(project, session, ids=None):
    with db() as conn:
        rows = conn.execute("""SELECT id FROM documents WHERE project=? AND chat_session=?
                               AND status='ready' AND chat_removed=0
                               AND (? IS NULL OR id IN (SELECT value FROM json_each(?))) ORDER BY rowid""",
                            (project, session, None if ids is None else 1, dump(ids or []))).fetchall()
    return [row["id"] for row in rows]


def material_parts(project, session, ids):
    selected = []
    with db() as conn:
        docs = conn.execute("""SELECT id,name,format FROM documents WHERE project=? AND chat_session=? AND chat_removed=0
                               AND status='ready' AND id IN (SELECT value FROM json_each(?)) ORDER BY rowid""",
                            (project, session, dump(ids))).fetchall()
        for doc in docs:
            parts, bibliography = split_thesis(document_pages(conn, doc["id"]), {})
            for position, part in enumerate(parts, 1):
                if part["review"]:
                    continue
                selected.append({**part, "document": doc["id"], "name": doc["name"], "format": doc["format"],
                                 "paragraph": position, "bibliography": bibliography})
    return selected


def material_excerpts(parts, query, budget=6000, *, preserve_order=False):
    excerpts = []
    for part in parts:
        base = part.get("content_start", 0)
        for position, (first, last) in enumerate(excerpt_spans(part["text"][base:]).values(), 1):
            first, last = first + base, last + base
            excerpts.append({**part, "text": part["text"][first:last], "start": part["start"] + first,
                             "end": part["start"] + last, "sentence": position,
                             "part_first": part["start"], "id": f'{part["document"]}:{part["start"] + first}'})
    terms = query_terms(query)
    fits = sum(len(row["text"].encode()) + 75 for row in excerpts) <= budget
    if fits and preserve_order:
        return excerpts
    number = PARAGRAPH.search(normalize(query.split("\n", 1)[0]))
    field = {"pagina": "page", "frase": "sentence"}.get(number[2], "paragraph") if number else "paragraph"
    wanted = ORDINALS[number[1][:-1]] if number and number[1] else int(number[3]) if number else None
    excerpts.sort(key=lambda row: (bool(wanted and row[field] == wanted), len(terms & set(search_terms(row["text"])))),
                  reverse=True)
    if fits:
        return excerpts
    if os.environ.get("RERANKER_MODEL") and terms:
        try:
            scores = rerank_scores(query, excerpts[:32])
        except Exception:
            scores = []
        if scores:
            excerpts[:len(scores)] = [row for row, _ in sorted(zip(excerpts, scores),
                key=lambda pair: (bool(wanted and pair[0][field] == wanted), pair[1]), reverse=True)]
    limited = []
    for excerpt in excerpts:
        used = len(excerpt["text"].encode()) + 75
        if used <= budget:
            limited.append(excerpt)
            budget -= used
    if preserve_order:
        position = {part["document"]: index for index, part in reversed(list(enumerate(parts)))}
        limited.sort(key=lambda row: (position[row["document"]], row["page"], row["start"]))
    return limited


def prioritized(query, catalogue, bibliography, choices=None):
    ids = [key for marker in citation_markers(query)
           for key in resolve_sources(marker, bibliography, list(catalogue.values()), choices=choices)[0]]
    mention = author_mention(query, list(catalogue.values()))
    if mention:
        ids = list(dict.fromkeys([*ids, *mentioned_sources(mention, catalogue.values())]))
    normalized = normalize(query)
    matched = [doc["id"] for doc in catalogue.values()
               if any(value and len(value) >= 6 and normalize(value) in normalized
                      for value in (doc["metadata"].get("title"), doc["metadata"].get("doi")))]
    return set([*ids, *matched])


def indexed_legacy_theses(project, ids, query):
    # Older installations stored the thesis pages but omitted them from the search indexes.
    terms = query_terms(query)
    if not terms:
        return []
    with db() as conn:
        docs = conn.execute("""SELECT id,name,format FROM documents d WHERE project=? AND kind='thesis'
                              AND id IN (SELECT value FROM json_each(?))
                              AND NOT EXISTS (SELECT 1 FROM chunks c WHERE c.document=d.id)""",
                            (project, dump(ids))).fetchall()
        result = []
        for doc in docs:
            pages = document_pages(conn, doc["id"])
            by_page = {page["number"]: page for page in pages}
            for page, section, start, end, text in chunks(pages):
                if not by_page[page]["review"] and terms & set(search_terms(text)):
                    result.append({"id": f'{doc["id"]}:{page}:{start}', "document": doc["id"], "name": doc["name"],
                                   "page": page, "format": doc["format"], "printed": by_page[page]["printed"],
                                   "section": section, "text": text, "start": start, "end": end, "review": False})
    return sorted(result, key=lambda row: len(terms & set(search_terms(row["text"]))), reverse=True)[:12]


def relevant_rows(project, query, catalogue, preferred=(), *, focus=None):
    terms = query_terms(query)
    if not catalogue or (not terms and not preferred):
        return []
    if focus:
        subset = {key: catalogue[key] for key in focus if key in catalogue}
    else:
        subset = catalogue
    ids = list(subset)
    rows = retrieve(project, query, ids, candidate_limit=60, limit=12, passage_size=1100,
                    unrestricted=True, allow_lexical_fallback=True)
    rows = merge(rows, indexed_legacy_theses(project, ids, query))
    lexical_min = inference_threshold("RAG_LEXICAL_MIN", .55)
    rerank_min = inference_threshold("RAG_RERANK_MIN", .65)
    filtered = []
    for row in rows:
        if row.get("review") or len(row["text"].strip()) < 12 or reference_list(row["text"]):
            continue
        hits = terms & set(search_terms(row["text"]))
        lexical_match = bool(terms and len(hits) / len(terms) >= lexical_min
                             and len(hits) >= (1 if len(terms) == 1 else 2))
        score = row.get("rerank_score")
        if (score is not None and math.isfinite(score) and score >= rerank_min
                or score is None and lexical_match):
            filtered.append(row)
    if not filtered and rows:
        # The int8 reranker scores cross-language pairs low (a Portuguese passage for an English question can get
        # -3), while the multilingual embedding still ranks it near the top. Only when nothing passes the reranker,
        # accept passages whose vector similarity clears RAG_VECTOR_MIN; unrelated pairs measured below 0.45.
        vector_min = inference_threshold("RAG_VECTOR_MIN", .55)
        # A subject the library does not have can still share vocabulary with it ("algoritmos", "fadiga"). In 30 such
        # requests the best passage stayed below -4.8; in 46 about subjects it has, 45 were above.
        scored = [row["rerank_score"] for row in rows if row.get("rerank_score") is not None]
        if scored and max(scored) < float(os.environ.get("RAG_RERANK_FLOOR", "-4.8")):
            return []
        try:
            similarity = dict(semantic_hits(project, query, ids, 60))
        except Exception:
            similarity = {}
        filtered = [row for row in rows if not row.get("review") and not reference_list(row["text"]) and len(row["text"].strip()) >= 12
                    and similarity.get(row["id"], -1) >= vector_min]
    return sorted(filtered, key=lambda row: row["document"] not in preferred)


def lead_documents(groups, count=2):
    return list(dict.fromkeys(row["document"] for row in merge(*groups)))[:count]


def evidence_budget(groups, limit, bytes_limit=8400, leads=(), depth=4):
    """Balance the articles, but read further into the leading ones: the answer is often in their next passage."""
    selected, seen, per_document = [], set(), {}
    for row in merge(*groups):
        signature = (row["document"], row["page"], " ".join(row["text"].split()))
        if signature in seen:
            continue
        seen.add(signature)
        count = per_document.get(row["document"], 0)
        per_document[row["document"]] = count + 1
        selected.append((0 if row["document"] in leads and count < depth else count, row))
    rows = []
    for _, row in sorted(selected, key=lambda pair: pair[0]):
        used = len(row["text"].encode()) + 105
        if used <= bytes_limit:
            rows.append(row)
            bytes_limit -= used
        if len(rows) >= limit:
            break
    return rows

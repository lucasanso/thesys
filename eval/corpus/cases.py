"""R-03/R-04: generates labelled deep-analysis cases from real (citing sentence, cited passage) pairs.

Runs inside the worker image (needs thesys.nli and the LLM settings):
    docker compose ... run --rm --no-deps -e PYTHONPATH=/app -e PREWARM_MODELS=0 -e NLI_PROVIDER=cpu \
        -v <repo>/eval/corpus:/tmp/corpus worker python -u /tmp/corpus/cases.py

Pairs: a body sentence of a citing article that cites exactly one work held in the corpus, and the passage of that
work that the local NLI model finds entailing it (>= 0.85). Each transformation sets the label by construction:

  paráfrase (two LLMs must agree it keeps the meaning, NLI must still entail)  -> sustentada
  frase citante original                                                        -> sustentada
  controle com ruído de PDF (hifenização, ligaduras, números de linha)          -> sustentada (controle)
  número alterado na mesma medida (deterministic, no LLM)                       -> contraditória
  sentido invertido (LLM, NLI must find contradiction, second LLM agrees)       -> contraditória
  população ou condição generalizada (LLM, second LLM agrees)                   -> parcial
  correlação convertida em causa (LLM, only for association findings)          -> não sustentada
  afirmação de outro artigo atribuída a esta fonte (NLI checks it is not here)  -> fora do escopo da fonte
  citação removida                                                              -> sem referência
  citação de obra ausente da biblioteca                                         -> fonte não disponível

R-04: works with two versions (same normalised title) are grouped as one; citations follow ABNT
(SOBRENOME FILHO, ANO) or APA; paraphrases on which the two verifier models disagree are dropped.
Deterministic for a given SEED and LLM cache (data/llm_cache.json keeps every model answer).
Output: data/cases-tuning.json and data/cases-validation.json (seal the latter with release.py seal).
"""
import hashlib, json, os, random, re, sys, unicodedata
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ncbi  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SEED = int(os.environ.get("SEED", "2026"))
GEN_MODEL = os.environ.get("GEN_MODEL") or os.environ.get("LLM_CLAIMS_MODEL") or os.environ.get("LLM_MODEL")
CHECK_MODEL = os.environ.get("CHECK_MODEL") or os.environ.get("LLM_CHAT_MODEL") or "sabiazinho-4"
JUDGE_MODEL = os.environ.get("LLM_MODEL", "")


VENDORS = (("sabia", "maritaca"), ("gpt", "openai"), ("o1", "openai"), ("o3", "openai"), ("o4", "openai"),
           ("claude", "anthropic"), ("gemini", "google"), ("gemma", "google"), ("llama", "meta"),
           ("qwen", "alibaba"), ("mistral", "mistral"), ("deepseek", "deepseek"))


def family(model):
    name = (model or "").lower().rsplit("/", 1)[-1]
    return next((vendor for prefix, vendor in VENDORS if name.startswith(prefix)), re.split(r"[-_:.]", name)[0])


# Circularity: a case generated or checked by the judge's own model family is marked, and the report shows those
# cases apart. The deterministic transformations and the local NLI check (mDeBERTa) never depend on the LLM.
CIRCULAR = family(GEN_MODEL) == family(JUDGE_MODEL) or family(CHECK_MODEL) == family(JUDGE_MODEL)
INVERSIONS = [(r"\bincreased\b", "decreased"), (r"\bdecreased\b", "increased"), (r"\bincreases\b", "decreases"),
              (r"\bdecreases\b", "increases"), (r"\bhigher\b", "lower"), (r"\blower\b", "higher"),
              (r"\bgreater\b", "smaller"), (r"\bimproved\b", "worsened"), (r"\breduced\b", "increased"),
              (r"\bwas associated with\b", "was not associated with"),
              (r"\bwere associated with\b", "were not associated with"),
              (r"\bis associated with\b", "is not associated with"),
              (r"\bare associated with\b", "are not associated with"),
              (r"\bsignificantly\b", "not significantly")]
POPULATIONS = [(r"\b(older|elderly) (adults|people|patients|women|men)\b", r"adults of all ages"),
               (r"\b(women|men)\b", "adults"), (r"\bpatients with [a-z -]+?\b(?=[,.;]| who| in)", "all patients"),
               (r"\bin (mice|rats)\b", "in humans"), (r"\bchildren\b", "people of all ages")]


def invert_by_rule(sentence):
    """Deterministic inversion of the direction of the finding (preferred over the LLM version)."""
    for pattern, replacement in INVERSIONS:
        if re.search(pattern, sentence):
            return re.sub(pattern, replacement, sentence, count=1)
    return None


def generalize_by_rule(sentence):
    for pattern, replacement in POPULATIONS:
        if re.search(pattern, sentence, re.I):
            return re.sub(pattern, replacement, sentence, count=1, flags=re.I)
    return None
ENTAIL = 0.85
LLM_TRANSFORMS = {"parafrase", "sentido_invertido", "generalizacao", "correlacao_para_causa", "citacao_removida",
                  "atribuida_a_outra_obra"}
CLASSES = ("sustentada", "contraditória", "parcial", "não sustentada", "fora do escopo da fonte",
           "sem referência", "fonte não disponível")
WORD = re.compile(r"[a-zà-ÿ]{4,}")
NUMBER = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(\s?%)?")
ASSOCIATION = re.compile(r"(?i)\b(associat\w*|correlat\w*|linked|related to|relationship)\b")


# ---------- LLM with a persistent cache (determinism) ----------
_cache_path = os.path.join(DATA, "llm_cache.json")
_cache = json.load(open(_cache_path, encoding="utf-8")) if os.path.exists(_cache_path) else {}
_client = None


def ask(model, prompt):
    global _client
    key = hashlib.sha256(f"{model}\n{prompt}".encode()).hexdigest()
    if key not in _cache:
        if _client is None:
            from openai import OpenAI
            _client = OpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"], timeout=120)
        try:
            response = _client.chat.completions.create(model=model, temperature=0, response_format={"type": "json_object"},
                                                       messages=[{"role": "user", "content": prompt}])
            _cache[key] = json.loads(response.choices[0].message.content or "{}")
        except Exception as failure:
            print("LLM falhou:", type(failure).__name__, flush=True)
            return {}
    return _cache[key]


def save_cache():
    json.dump(_cache, open(_cache_path, "w", encoding="utf-8"), ensure_ascii=False)


# ---------- corpus ----------
def norm_title(title):
    title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9]+", title))


def sentences(article):
    body = article.find("body")
    out = []
    for paragraph in (body.iter("p") if body is not None else []):
        text = ncbi.text(paragraph)
        out.extend(s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if 40 <= len(s) <= 500)
    abstract = article.find(".//abstract")
    if abstract is not None:
        out = re.split(r"(?<=[.!?])\s+(?=[A-Z])", ncbi.text(abstract)) + out
    return out


def load():
    ids = json.load(open(os.path.join(HERE, "ids.json"), encoding="utf-8"))["documents"]
    split = json.load(open(os.path.join(HERE, "split.json"), encoding="utf-8"))
    articles = {}
    for name in os.listdir(os.path.join(DATA, "xml")):
        try:
            articles[name[:-4]] = ET.parse(os.path.join(DATA, "xml", name)).getroot()
        except ET.ParseError:
            pass
    return ids, split, articles


def citation_text(meta, style):
    authors = meta["authors"] or ["Anônimo"]
    year = meta["year"] or "s.d."

    def abnt(name):  # R-04: "Silva Filho" -> "SILVA FILHO"; particles stay out of the entry word
        return name.upper()

    if style == "abnt":
        names = abnt(authors[0]) + (" et al." if len(authors) > 2 else f"; {abnt(authors[1])}" if len(authors) == 2 else "")
    else:
        names = authors[0] + (" et al." if len(authors) > 2 else f" & {authors[1]}" if len(authors) == 2 else "")
    return f"({names}, {year})"


def pdf_noise(sentence, rng):
    """Control case: the kind of damage a PDF text layer has, meaning unchanged."""
    words = sentence.split()
    long = [i for i, w in enumerate(words) if len(w) > 9 and w.isalpha()]
    if long:
        i = rng.choice(long)
        words[i] = words[i][:5] + "-\n" + words[i][5:]
    text = " ".join(words).replace("fi", "ﬁ").replace("fl", "ﬂ")
    middle = len(text) // 2
    cut = text.find(" ", middle)
    return text[:cut] + f" {rng.randint(10, 60)} " + text[cut + 1:] if cut > 0 else text


def change_number(claim, passage, rng):
    """Same measure, different value: a number shared by claim and passage is moved clearly away."""
    shared = [m for m in NUMBER.finditer(claim) if m.group(1) in passage and not re.fullmatch(r"(19|20)\d\d", m.group(1))]
    if not shared:
        return None
    match = rng.choice(shared)
    value = float(match.group(1).replace(",", "."))
    if value == 0:
        return None
    new = value * rng.choice((0.4, 0.5, 2.0, 2.5))
    if match.group(2) and new >= 100:
        new = value * 0.5
    decimals = len(match.group(1).split(".")[-1]) if "." in match.group(1) else 0
    text = f"{new:.{decimals}f}" if decimals else str(int(round(new)))
    if text == match.group(1):
        return None
    return claim[:match.start(1)] + text + claim[match.end(1):]


def best_passage(sentence, cited_sentences, nli):
    words = set(WORD.findall(sentence.lower()))
    if len(words) < 4:
        return None
    ranked = sorted(cited_sentences, key=lambda s: -len(words & set(WORD.findall(s.lower()))))[:8]
    windows = [" ".join(cited_sentences[max(0, i - 1):i + 2]) for i in
               [cited_sentences.index(s) for s in ranked]]
    if not windows:
        return None
    scores = nli.classify([(w, sentence) for w in windows])
    best = max(range(len(windows)), key=lambda i: scores[i][0])
    if scores[best][0] >= ENTAIL and scores[best][2] < 0.1:
        return windows[best], scores[best][0]
    return None


def main():
    from thesys import nli
    rng = random.Random(SEED)
    ids, split, articles = load()
    side_of = {p: "tuning" for p in split["tuning"]} | {p: "validation" for p in split["validation"]}
    blocked_in_validation = set(split.get("shared_cited_kept_in_tuning", []))
    pre_cutoff = set(split.get("validation_pre_cutoff", []))
    meta = {p: ncbi.metadata(a) for p, a in articles.items()}
    # R-04: two versions of one work (same normalised title) count as one; keep the lowest PMCID as canonical.
    canonical, by_title = {}, {}
    for pmcid in sorted(meta):
        key = norm_title(meta[pmcid]["title"])
        canonical[pmcid] = by_title.setdefault(key, pmcid) if key else pmcid
    cited_text = {}
    refmap_path = os.path.join(DATA, "refmap.json")
    refmap = json.load(open(refmap_path)) if os.path.exists(refmap_path) else {}
    cases = []
    for doc in ids:
        citing = articles.get(doc["pmcid"])
        side = side_of.get(doc["pmcid"])
        if citing is None or not side:
            continue
        refs = ncbi.references(citing)
        if doc["pmcid"] not in refmap:
            keys = [r.get("pmid") or r.get("doi") for r in refs.values() if not r.get("pmcid")]
            refmap[doc["pmcid"]] = ncbi.to_pmcid([k for k in keys if k])
            json.dump(refmap, open(refmap_path, "w"))
        mapping = refmap[doc["pmcid"]]
        held = set(doc["cited"]) - (blocked_in_validation if side == "validation" else set())
        target = {rid: canonical.get(r.get("pmcid") or mapping.get(r.get("pmid") or r.get("doi") or "", ""))
                  for rid, r in refs.items()}
        pairs, unavailable = [], []
        for sentence, rids in ncbi.citations(citing):
            clean = re.sub(r"\s*[\[(]\s*[,;–-]*\s*[\])]", "", sentence).strip()
            clean = re.sub(r"\s+([.,;])", r"\1", clean)
            if len(set(rids)) != 1 or not 60 <= len(clean) <= 400:
                continue
            work = target.get(rids[0])
            if work and work in held and work in articles:
                if work not in cited_text:
                    cited_text[work] = sentences(articles[work])
                found = best_passage(clean, cited_text[work], nli)
                if found:
                    pairs.append({"sentence": clean, "work": work, "passage": found[0], "entail": round(found[1], 3)})
            elif not work or work not in articles:
                ref = refs.get(rids[0], {})
                if ref.get("surname") and ref.get("year"):
                    unavailable.append({"sentence": clean, "ref": ref})
        rng.shuffle(pairs)
        pairs = pairs[:int(os.environ.get("PAIRS_PER_DOC", "12"))]
        print(doc["pmcid"], side, "pares", len(pairs), "sem obra na biblioteca", len(unavailable), flush=True)

        def case(label, transform, claim, work, style=None, **extra):
            cite = citation_text(meta[work], style) if style and work else extra.pop("citation", "")
            cases.append({"id": hashlib.sha256(f"{doc['pmcid']}|{transform}|{claim}".encode()).hexdigest()[:16],
                          "side": side, "area": doc["area"], "citing": doc["pmcid"], "label": label,
                          "transform": transform, "claim": claim, "citation": cite, "doc": work,
                          "circular": CIRCULAR and transform in LLM_TRANSFORMS,
                          "pre_cutoff": doc["pmcid"] in pre_cutoff, **extra})

        for index, pair in enumerate(pairs):
            sentence, work, passage = pair["sentence"], pair["work"], pair["passage"]
            style = "abnt" if rng.random() < 0.5 else "apa"
            base = {"passage": passage}
            if index % 3 == 0:
                case("sustentada", "original", sentence, work, style, **base)
            elif index % 3 == 1:
                case("sustentada", "controle_ruido_pdf", pdf_noise(sentence, rng), work, style, control=True, **base)
            changed = change_number(sentence, passage, rng)
            if changed:
                case("contraditória", "numero_alterado", changed, work, style, **base)
            ruled = invert_by_rule(sentence)
            if ruled and nli.classify([(passage, ruled)])[0][2] >= .5:
                case("contraditória", "inversao_regra", ruled, work, style, **base)
            widened = generalize_by_rule(sentence)
            if widened and widened != sentence:
                case("parcial", "generalizacao_regra", widened, work, style, **base)
            out = ask(GEN_MODEL, "Frase de um artigo científico:\n" + sentence + "\n\nTrecho da fonte citada:\n" + passage +
                      "\n\nResponda em JSON, em português do Brasil e no estilo de uma tese, com:\n"
                      '"parafrase": a mesma afirmação com outras palavras, mesmos números, população e direção;\n'
                      '"inversao": a mesma afirmação com o resultado invertido (aumenta↔diminui, associado↔não associado);\n'
                      '"generalizacao": a mesma afirmação estendida a uma população ou condição mais ampla do que a do trecho;\n'
                      '"causalidade": se a frase relata associação ou correlação, a mesma afirmação dizendo que um fator CAUSA '
                      'o outro; senão, "".\nNão cite autores.')
            paraphrase, inverted = (out.get("parafrase") or "").strip(), (out.get("inversao") or "").strip()
            general, causal = (out.get("generalizacao") or "").strip(), (out.get("causalidade") or "").strip()
            checks = [(passage, x) for x in (paraphrase, inverted) if x]
            scores = dict(zip([x for _, x in checks], nli.classify(checks))) if checks else {}
            if paraphrase and scores.get(paraphrase, (0, 0, 0))[0] >= ENTAIL:
                verdict = ask(CHECK_MODEL, "As duas frases dizem a mesma coisa (mesmos números, população e direção do efeito)? "
                              'Responda JSON {"mesmo_sentido": true|false}.\nA: ' + sentence + "\nB: " + paraphrase)
                if verdict.get("mesmo_sentido") is True:
                    case("sustentada", "parafrase", paraphrase, work, style, **base)
                    case("sem referência", "citacao_removida", paraphrase, work, None, **base)
                    pair["paraphrase"] = paraphrase
            if inverted and scores.get(inverted, (0, 0, 0))[2] >= ENTAIL:
                verdict = ask(CHECK_MODEL, "A frase B contradiz a frase A (resultado invertido)? "
                              'Responda JSON {"contradiz": true|false}.\nA: ' + sentence + "\nB: " + inverted)
                if verdict.get("contradiz") is True:
                    case("contraditória", "sentido_invertido", inverted, work, style, **base)
            if general:
                verdict = ask(CHECK_MODEL, "A frase B afirma o mesmo resultado que A, mas para uma população ou condição mais "
                              'ampla do que A sustenta? Responda JSON {"generaliza": true|false}.\nA: ' + sentence + "\nB: " + general)
                if verdict.get("generaliza") is True:
                    case("parcial", "generalizacao", general, work, style, **base)
            if causal and ASSOCIATION.search(sentence + " " + passage):
                verdict = ask(CHECK_MODEL, "A frase A relata só associação/correlação e a frase B afirma relação de causa? "
                              'Responda JSON {"causa_sem_base": true|false}.\nA: ' + sentence + "\nB: " + causal)
                if verdict.get("causa_sem_base") is True:
                    case("não sustentada", "correlacao_para_causa", causal, work, style, **base)
        # Claim of another work attributed to this one, checked not to be supported by the cited work.
        for first, second in zip(pairs, pairs[1:] + pairs[:1]):
            if first["work"] == second["work"] or not second.get("paraphrase"):
                continue
            window = best_passage(second["paraphrase"], cited_text[first["work"]], nli)
            if window is None:
                case("fora do escopo da fonte", "atribuida_a_outra_obra", second["paraphrase"], first["work"],
                     rng.choice(("abnt", "apa")), true_source=second["work"])
        rng.shuffle(unavailable)
        for item in unavailable[:int(os.environ.get("UNAVAILABLE_PER_DOC", "4"))]:
            ref = item["ref"]
            surname = ref["surname"].upper() if rng.random() < 0.5 else ref["surname"]
            case("fonte não disponível", "obra_fora_da_biblioteca", item["sentence"], None,
                 citation=f"({surname} et al., {ref['year']})")
        save_cache()
    save_cache()
    for side in ("tuning", "validation"):
        chosen = [c for c in cases if c["side"] == side]
        json.dump(chosen, open(os.path.join(DATA, f"cases-{side}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        counts = {label: sum(c["label"] == label for c in chosen) for label in CLASSES}
        print(side, len(chosen), counts, "controles", sum(bool(c.get("control")) for c in chosen))


if __name__ == "__main__":
    main()

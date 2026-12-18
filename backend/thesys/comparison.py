"""Compare every extracted target passage with every selected source batch."""
import logging
import re
from decimal import Decimal
from itertools import chain

from pydantic import ValidationError

from .evidence import CLASSES, MODEL_CLASSES, Judgment, Quote, literal_evidence, normalize, quote_span
from .numbers import different_scope as incompatible_groups
from .findings import indeterminate
from .segmentation import excerpt_spans
from .confidence import estimate_confidence
from .db import dump
from .llm import BOOLEAN, ContextFailure, STRING, InvalidJSON, Paused, Refused, Truncated, array, cached_response, call, digest, object_schema, save_response
from .retrieval import readable

VERSION = "comparison-1"
LOG = logging.getLogger(__name__)
EVIDENCE_SCOPES = ("direto", "parcial", "incompatível", "incerto")
RATE = re.compile(r"(?<![\w.,])[+−-]?\d+(?:[.,]\d+)?\s*%")
QUALIFIED_RATE = re.compile(
    r"\b(?:até|cerca de|aproximadamente|pelo menos|mais de|menos de|intervalo de confiança|up to|about|around|"
    r"approximately|at least|more than|less than|confidence interval)\b"
    r"|\d\s*(?:a|e|to|and|[-–])\s*\d+(?:[.,]\d+)?\s*%", re.I,
)
NAMED_TRIAL = re.compile(
    r"\b(?:ensaio|estudo|experimento|protocolo)\s+(?:cl[ií]nico\s+|randomizado\s+)?([A-Z][\w-]{3,})\b"
    r"|\b([A-Z][\w-]{3,})\s+(?:[\w]+[- ](?:day|week|month|year)\s+)?(?:randomized\s+)?"
    r"(?:trial|study|experiment|protocol)\b"
)
DURATION = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
                      r"|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze)"
                      r"[- ](day|week|month|year|dia|semana|mes|mese|ano)s?\b")
DURATION_NUMBERS = {word: number for words in (
    "one two three four five six seven eight nine ten eleven twelve",
    "um dois tres quatro cinco seis sete oito nove dez onze doze",
) for number, word in enumerate(words.split(), 1)} | {"uma": 1, "duas": 2}
DURATION_UNITS = {"dia": "day", "semana": "week", "mes": "month", "mese": "month", "ano": "year"}
POPULATIONS = {
    "adults": r"adult(?:o|a)?s?",
    "children": r"children|child|criancas?",
    "adolescents": r"adolescents?|adolescentes?|teenagers?",
}
MEASURES = {
    "accuracy": r"accuracy|acuracia|exatidao",
    "sensitivity": r"sensitivity|sensibilidade",
    "specificity": r"specificity|especificidade",
    "mortality": r"mortality|mortalidade",
    "reading speed": r"reading speed|velocidade de leitura",
    "sleep": r"sleep(?: scores?| quality)?|sono|qualidade do sono",
}
CHANGE = {"increase": r"increas\w*|improv\w*|aument\w*|melhor\w*",
          "decrease": r"decreas\w*|reduc\w*|reduz\w*|diminu\w*"}
AMBIGUOUS_TRIAL = re.compile(
    r"\b(?:placebo|controle|control|subgrupo|subgroup|homens|mulheres|women|men|idosos|older|"
    r"would|could|estimated|expected|poderia|esperado|estimado|did not|nao|apenas|somente|only|except|exclu\w*|"
    r"porque|devido|because|caused|attributed|atribu\w*)\b"
)
GENERIC_TRIAL_NAMES = {"randomized", "controlled", "clinical", "pragmatic", "pilot", "prospective", "retrospective",
                       "first", "second", "this", "esse", "este", "piloto", "clinico", "randomizado"}
ALL_AGES = re.compile(r"\b(?:todas as faixas etarias|todas as idades|all age groups|all ages)\b")
AGES_UNREPORTED = re.compile(
    r"\b(?:other age groups|outras faixas etarias)\b[^.!?]{0,80}"
    r"\b(?:not reported|unreported|unavailable|nao (?:foram |foi )?(?:relatad\w*|disponiv\w*))\b",
)
CAUSAL_CLAIM = re.compile(r"\b(?:causou|causaram|causad[oa]|caused|led to|resulted in)\b")
CAUSAL_LIMIT = re.compile(
    r"\b(?:cannot establish|could not establish|does not establish|does not permit establishing|did not permit establishing|"
    r"nao (?:permite|permitiu|pode|foi possivel) (?:estabelecer|inferir))\b[^.!?]{0,100}\bcaus\w*\b"
)
CAUSAL_NEGATION = re.compile(r"\b(?:nao|nunca|not|never)(?:\s+\w+){0,3}\s+(?:caus\w*|led to|resulted in)\b")


def scope_of(evaluation):
    if not isinstance(evaluation, dict):
        return None
    dimensions = [evaluation.get(key) for key in ("population", "measure", "conditions")]
    if any(value not in EVIDENCE_SCOPES for value in dimensions):
        return None
    return next((grade for grade in ("incompatível", "incerto", "parcial") if grade in dimensions), "direto")


def point_rates(target, original, evidence):
    texts = (target, original, evidence)
    rates = [RATE.findall(text) for text in texts]
    if any(len(values) != 1 for values in rates) or any(QUALIFIED_RATE.search(text) for text in texts):
        return None
    labels = [values[0] for values in rates]
    values = [Decimal(label.replace("%", "").replace(",", ".").replace("−", "-").strip()) for label in labels]
    if values[0] == values[1]:
        return labels[0], labels[2], values[0] != values[2]
    return None


def trial_names(text):
    return {normalize(first or last) for first, last in NAMED_TRIAL.findall(text)} - GENERIC_TRIAL_NAMES


def scope_terms(text, choices):
    return {key for key, pattern in choices.items() if re.search(fr"\b(?:{pattern})\b", text)}


def trial_scope(text, *, within=None):
    """Return a signature only for explicitly comparable changes in a named trial."""
    plain = normalize(text)
    periods = {(int(value) if value.isdigit() else DURATION_NUMBERS[value], DURATION_UNITS.get(unit, unit))
               for value, unit in DURATION.findall(plain)}
    features = [trial_names(text), periods, *(scope_terms(plain, choices) for choices in (POPULATIONS, MEASURES, CHANGE))]
    if AMBIGUOUS_TRIAL.search(plain) or re.search(r"[.!?]\s+(?=\S)", text.strip()):
        return None
    if within is not None:
        return within if features[3] and all(not seen or seen == {actual} for seen, actual in zip(features, within)) else None
    if (any(len(values) != 1 for values in features)
            or not re.search(r"\b(?:baseline|valor inicial|linha de base|linha basal)\b", plain)):
        return None
    return tuple(next(iter(values)) for values in features)


def documented_limits(target, original, quote, context):
    names = trial_names(original)
    if len(names) != 1 or names != trial_names(context):
        return {}
    target, original, quote, context = map(normalize, (target, original, quote, context))
    measures = scope_terms(original, MEASURES)
    if len(measures) != 1 or measures != scope_terms(context, MEASURES):
        return {}
    population = scope_terms(context, POPULATIONS)
    if (ALL_AGES.search(original) and ALL_AGES.search(target) and AGES_UNREPORTED.search(quote)
            and len(population) == 1 and scope_terms(original, CHANGE) == scope_terms(context, CHANGE) == {"increase"}):
        groups = {"adults": "adultos", "children": "crianças", "adolescents": "adolescentes"}
        group = groups[next(iter(population))]
        return {"verdict": "parcial", "scope_match": "parcial", "needs_review": True,
                "rationale": f"A fonte relata a melhora em {group} e informa que não apresentou resultados das demais faixas etárias.",
                "recommendation": "Restrinja a afirmação à faixa etária estudada ou cite evidências para os outros grupos."}
    if (CAUSAL_CLAIM.search(original) and CAUSAL_CLAIM.search(target) and CAUSAL_LIMIT.search(quote)
            and not any(CAUSAL_NEGATION.search(text) or CAUSAL_LIMIT.search(text) for text in (target, original))
            and len(population) == 1 and population == scope_terms(original, POPULATIONS)):
        return {"verdict": "não sustentada", "scope_match": "direto", "needs_review": True,
                "explicit_limitation": True,
                "rationale": "O artigo relata o resultado, mas declara que seu desenho não permite atribuir a causa à intervenção.",
                "recommendation": "Descreva a associação observada e preserve a limitação declarada no artigo."}
    return {}


def find_documented_limit(target, original, row):
    context = row["text"]
    for start, end in excerpt_spans(context).values():
        candidate = context[start:end]
        limits = documented_limits(target, original, candidate, context)
        if limits:
            verified = literal_evidence([Quote(chunk_id=row["id"], quote=candidate)], [row], allow_short_source=True)
            if verified:
                return {**limits, "evidence": verified}
    return {}


def include_documented_limit(target, original, evidence, row):
    limits = documented_limits(target, original, evidence[0]["quote"], row["text"])
    if limits:
        return limits
    limits = find_documented_limit(target, original, row)
    if limits:
        evidence.extend(limits.pop("evidence"))
    return limits


def passages(pages, size, overlap=0):
    for page in pages:
        text = page["text"]
        start = 0
        while start < len(text):
            end = min(start + size, len(text))
            if end < len(text):
                boundary = max(text.rfind("\n", end - size // 4, end), text.rfind(" ", end - size // 4, end))
                if boundary >= 0:
                    end = boundary + 1
            if text[start:end].strip():
                yield {"page": page["number"], "start": start, "end": end, "text": text[start:end],
                       "review": page["review"], "printed": page["printed"]}
            if end == len(text):
                break
            start = end - overlap


def source_batches(conn, corpus):
    batch = []
    size = 0
    for source in corpus:
        pages = conn.execute("SELECT * FROM pages WHERE document=? ORDER BY number", (source["id"],))
        for piece in passages(pages, 1800, overlap=160):
            weight = len(dump(piece["text"]).encode()) + 100
            if batch and size + weight > 4200:
                yield batch
                batch, size = [], 0
            batch.append({**piece, "id": f"{source['id']}:{piece['page']}:{piece['start']}", "document": source["id"],
                          "name": source["name"], "format": source["format"], "section": "Fonte de comparação"})
            size += weight
    if batch:
        yield batch


def cited_quote(item, aliases):
    """Repair a swapped passage number only for a unique literal match in the same article."""
    source = aliases[item.chunk_id]
    quote = item.quote.strip()
    if 30 <= len(quote) <= 1800 and quote_span(source["text"], quote) is None:
        matches = [row for row in aliases.values() if row["document"] == source["document"]
                   and not row.get("review") and quote_span(row["text"], quote)]
        if len(matches) == 1:
            source = matches[0]
    return Quote(chunk_id=source["id"], quote=item.quote)


def compare_batch(run, target, rows, *, purpose="comparison", second_reading=False, target_excerpt=None, tiebreak=False):
    order = [*rows[1::2], *rows[::2]] if tiebreak else list(reversed(rows)) if second_reading else rows
    aliases = {str(index): row for index, row in enumerate(order, 1)}
    payload = {"material": target, "sources": [{"chunk_id": alias, "text": readable(row["text"])} for alias, row in aliases.items()]}
    deep = purpose in {"deep_analysis", "deep_analysis_first"}  # _first: cheap first reading (O-06)
    original_excerpt = deep and target_excerpt is None
    revision = VERSION
    if deep:
        if original_excerpt:
            payload["original_excerpt"] = True
            revision = f"{run['prompt']}:original-excerpt-6"
        else:
            payload["target_excerpt"] = target_excerpt
            revision = f"{run['prompt']}:evidence-scope-11"
    key, cached = cached_response(run["project"], purpose, revision, [payload, rows, second_reading, tiebreak])
    if cached is not None:
        return cached
    schema = object_schema(verdict={"type": "string", "enum": list(MODEL_CLASSES)},
                           evidence={**array(object_schema(chunk_id={"type": "string", "enum": list(aliases)}, quote=STRING)),
                                     "maxItems": 3},
                           rationale=STRING, recommendation=STRING, needs_review=BOOLEAN,
                           issue_types=array(STRING), missing_information=array(STRING))
    if deep:
        fields = schema["properties"].copy()
        grade = {"type": "string", "enum": list(EVIDENCE_SCOPES)}
        checks = object_schema(population=grade, measure=grade, conditions=grade,
                               result_form={"type": "string", "enum": ["percentuais pontuais", "outro"]})
        schema = object_schema(evidence=fields.pop("evidence"), scope_checks=checks, **fields)
    instruction = ("Leia integralmente material e todos os trechos em sources. Avalie as afirmações factuais no material. "
                   "Use sustentada para apoio integral, parcial para apoio a parte do material, contraditória se a fonte "
                   "indicar explicitamente algo incompatível nas mesmas condições, não sustentada se a fonte pertinente "
                   "não justificar a afirmação, ou indeterminada quando faltar informação, contexto ou pertinência. "
                   "Copie em evidence pelo menos uma frase literal de sources com seu chunk_id, inclusive para "
                   "indeterminada. Se uma fonte for muito curta, copie-a inteira. Em rationale, explique em português a relação com o material, incluindo os valores "
                   "relevantes. Seja breve. Não estime percentuais de confiança.")
    if deep:
        target_instruction = "Confira se material está expresso em target_excerpt. "
        if original_excerpt:
            target_instruction = (
                "Material é um trecho literal, possivelmente com várias afirmações. Avalie somente as afirmações "
                "factuais que estão explícitas. Se o trecho não contiver nenhuma, use indeterminada e diga isso. "
                "Use sustentada se a evidência cobrir todas as afirmações factuais e parcial se cobrir apenas parte. "
                "Para uma contradição, identifique em rationale a afirmação específica e o que a fonte diz sobre ela. "
                "Um valor que diverge da fonte para a mesma medida é contradição, e não apoio parcial. "
            )
        instruction = (
            target_instruction + "Encontre a passagem mais pertinente em sources e copie "
            "a frase literal com chunk_id em evidence, preservando o idioma. Em scope_checks, julgue separadamente population "
            "(quem foi estudado), measure (o que foi medido e em qual unidade) e conditions (o ensaio e suas condições). "
            "Nesses três campos, use direto se forem comparáveis, parcial se só uma parte for comparável, incompatível se "
            "forem diferentes, incerto se faltarem detalhes. Muitas afirmações não têm população nem condições: definições, "
            "conceitos, normas, argumentos, fatos históricos e mecanismos. Se o material não delimita um desses campos, ele "
            "não restringe a comparação: use direto quando a fonte trata do mesmo objeto. Nenhum desses campos depende dos valores de resultado. "
            "Use percentuais pontuais em result_form somente se ambos os textos informarem um único resultado percentual "
            "exato para a mesma medida e unidade. Use outro para limites, intervalos, metas ou medidas diferentes. "
            "Só depois compare os valores e escolha o verdict. "
            "Exemplo: no mesmo ensaio de solo, 12 mg/kg de fósforo comparado com 5 mg/kg de fósforo tem escopo direto "
            "e veredito contraditória. Um resultado sobre fósforo no solo comparado com uma afirmação sobre fósforo "
            "na água tem escopo incompatível e veredito indeterminada. Valores iguais no mesmo escopo sustentam a afirmação. "
            "Compare um a um os números do material com os da fonte: percentuais, médias, razões de chance e de risco, "
            "intervalos de confiança, valores de p e seus limiares, idades, tamanhos de amostra e número de estudos. "
            "Se um único valor divergir do que a fonte informa para a mesma medida, população e condições, o veredito é "
            "contraditória, mesmo que todo o resto esteja correto; não use parcial nesse caso, e cite o valor da fonte "
            "em rationale. Use parcial somente quando a fonte confirma uma parte do material e não trata do restante. "
            "Uma população incluída no grupo mais amplo da afirmação é cobertura parcial, mesmo se os outros grupos "
            "não tiverem sido avaliados. Use não sustentada somente quando a fonte "
            "pertinente contiver informação que não justifique a alegação; silêncio ou falta de contexto é indeterminada. "
            "Justifique em português em até duas frases, citando população, medida e valores relevantes."
        )
    instruction += " Para indeterminada, evidence pode ser vazio se não houver passagem pertinente. Explique a lacuna em rationale."
    if tiebreak:
        instruction += " Faça uma leitura independente. Confira se a população, a medida e o desenho do estudo são comparáveis."
    elif second_reading:
        instruction += " Faça uma segunda leitura e confira separadamente o escopo e os resultados numéricos."
    if deep and (second_reading or tiebreak):
        instruction += (
            " Copie de cada trecho somente o fragmento contínuo que decide a questão, sem traduzir, abreviar ou"
            " juntar frases distantes. Inclua a medida e o valor na citação. Em tabelas, conserve os rótulos."
            " Diferencie um valor errado sobre o mesmo estudo (número de grupos, duração, equipamento,"
            " coeficiente ou resultado) de um valor real sobre outra população ou outro desfecho."
            " O primeiro contradiz a descrição do estudo. O segundo não basta para contradizê-la."
            " Verifique também se a direção do efeito ou a negação foi invertida."
        )
    failure = "A avaliação não produziu uma citação que pudesse ser conferida no texto da fonte."

    def rejected(attempt, code):
        LOG.info("Judgment rejected %s", dump({"run_id": run["id"], "page": run.get("current_page"), "step": purpose,
                                               "attempt": attempt + 1, "code": code}))

    for attempt in range(2):
        retry = " Copie a citação exatamente como aparece na fonte, sem alterar pontuação ou números." if attempt else ""
        try:
            raw = call(run["project"], run["id"], purpose, instruction + retry, payload, schema,
                       **({"page": run["current_page"]} if run.get("current_page") else {}))
            judgment = Judgment.model_validate(raw)
        except ContextFailure:
            if len(rows) < 2:
                raise
            return compare_batch(run, target, rows[:max(1, len(rows) // 2)], purpose=purpose,
                                 second_reading=second_reading, target_excerpt=target_excerpt, tiebreak=tiebreak)
        except ValidationError:
            failure = "O modelo devolveu um julgamento fora do formato esperado."
            rejected(attempt, "schema_invalido")
            continue
        except (InvalidJSON, Refused, Truncated) as error:
            failure = str(error)
            rejected(attempt, error.code)
            continue
        checks = raw.get("scope_checks") if deep else None
        scope_match = scope_of(checks) if deep else None
        if deep and (not scope_match or checks.get("result_form") not in {"percentuais pontuais", "outro"}):
            failure = "O modelo não descreveu o escopo da evidência no formato esperado."
            rejected(attempt, "escopo_invalido")
            continue
        if any(item.chunk_id not in aliases for item in judgment.evidence):
            failure = "O modelo indicou um identificador de fonte que não existe na busca."
            rejected(attempt, "fonte_id_invalido")
            continue
        evidence = literal_evidence([cited_quote(item, aliases) for item in judgment.evidence],
                                    rows, allow_short_source=True)
        if (judgment.verdict in MODEL_CLASSES and (evidence or (evidence == [] and judgment.verdict == "indeterminada"))
                and judgment.rationale.strip() and not any(e["review_required"] for e in evidence)):
            result = {**judgment.model_dump(), "evidence": evidence}
            if deep:
                result["scope_match"] = scope_match
                result["scope_checks"] = {key: checks[key] for key in ("population", "measure", "conditions")}
                if len(evidence) == 1 and not original_excerpt:
                    original = payload["target_excerpt"]
                    quote = evidence[0]["quote"]
                    original_scope, source_scope = trial_scope(original), trial_scope(quote)
                    different_scope = (original_scope is not None and source_scope is not None
                                       and original_scope[:-1] != source_scope[:-1])
                    if different_scope:
                        result["scope_match"] = "incompatível"
                    confirmed_scope = (original_scope is not None
                                       and original_scope == source_scope == trial_scope(target, within=original_scope))
                    direct_scope = result["scope_match"] == "direto" and checks["result_form"] == "percentuais pontuais"
                    compatible = not different_scope and not incompatible_groups(original, quote)
                    rates = point_rates(target, original, quote) if compatible and (confirmed_scope or direct_scope) else None
                    if rates:
                        claimed, reported, conflict = rates
                        if conflict:
                            result.update(verdict="contraditória", scope_match="direto",
                                          rationale=f"A afirmação informa {claimed} e a fonte informa {reported} para a mesma medida.",
                                          recommendation="Confira o percentual e corrija a afirmação com base no artigo.",
                                          numeric_comparison={"target": original, "source": quote, "claimed": claimed, "reported": reported},
                                          issue_types=["divergência numérica"], missing_information=[], needs_review=True)
                        elif confirmed_scope:
                            result.update(verdict="sustentada", scope_match="direto",
                                          rationale=f"A afirmação e a fonte informam {reported} para a mesma medida no mesmo ensaio.",
                                          recommendation="Mantenha a referência ao estudo ao apresentar o percentual.",
                                          issue_types=[], missing_information=[], needs_review=False)
                    else:
                        row = next(row for row in rows if row["id"] == evidence[0]["chunk_id"])
                        limits = include_documented_limit(target, original, evidence, row)
                        if limits:
                            result.update(issue_types=[], missing_information=[], **limits)
            save_response(run["project"], key, result)
            return result
        failure = "A avaliação não produziu uma citação que pudesse ser conferida no texto da fonte."
        rejected(attempt, "evidencia_invalida")
    if deep:
        return {"verdict": "indeterminada", "scope_match": "incerto", "evidence": [],
                "rationale": failure}
    raise Paused(f"{failure} Retome para tentar novamente.")


def comparison_finding(run, part, index, batches):
    claim = {"claim_id": digest([run["document"], index]), "claim": f"Trecho {index + 1}", "quote": part["text"],
             "citation": "", "location": {"document": run["document"], "page": part["page"],
                                          "start": part["start"], "end": part["end"]}}
    judgments = [compare_batch(run, part["text"], batch) for batch in batches]
    by_verdict = {label: [judgment for judgment in judgments if judgment["verdict"] == label] for label in CLASSES}
    supports = by_verdict["sustentada"] or by_verdict["parcial"]
    conflicts = by_verdict["contraditória"]
    mixed = bool(supports and conflicts)
    if mixed:
        verdict, chosen = "parcial", [supports[0], conflicts[0]]
    elif conflicts:
        verdict, chosen = "contraditória", conflicts
    elif supports:
        verdict, chosen = supports[0]["verdict"], supports
    elif by_verdict["não sustentada"]:
        verdict, chosen = "não sustentada", by_verdict["não sustentada"]
    else:
        return indeterminate(claim, judgments[0]["rationale"])

    # Prefer evidence from distinct parts of the selected sources, keeping the report concise.
    evidence = list({(e["document"], e["page"], e["start"], e["end"]): e for e in
                     chain.from_iterable(item["evidence"][:(1 if mixed else 3)] for item in chosen)}.values())[:8]
    primary = chosen[0]
    pending = mixed or any(item["needs_review"] or item["missing_information"] for item in chosen)
    rationale = " ".join(dict.fromkeys(item["rationale"] for item in chosen[:2]))
    if mixed:
        rationale = "As fontes contêm evidências de apoio e de contradição. " + rationale
    return {**claim, **primary, "verdict": verdict, "evidence": evidence, "rationale": rationale,
            "needs_review": pending or verdict != "sustentada", "severity": "revisão" if pending or verdict != "sustentada" else "baixa",
            "assessment": "comparação integral", "complementary": [],
            "confidence": estimate_confidence(verdict, evidence, pending=pending)}


def comparison_summary(results):
    classes = {item["verdict"] for item in results}
    if len(classes) == 1:
        verdict = next(iter(classes))
    elif classes & {"sustentada", "parcial"}:
        verdict = "parcial"
    elif "contraditória" in classes:
        verdict = "contraditória"
    else:
        verdict = "indeterminada"
    evidence = [quote for item in results for quote in item["evidence"]]
    return {"verdict": verdict, "confidence": estimate_confidence(verdict, evidence, pending=len(classes) > 1)}

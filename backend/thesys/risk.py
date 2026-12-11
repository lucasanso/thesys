"""Indicador de possível alucinação.

Marca afirmações cujo conteúdo não tem lastro verificável nas fontes: referência que não existe na lista da tese,
fonte citada que não trata do assunto, fonte que diz o contrário, números que não aparecem na fonte. É um alerta
de revisão, não uma conclusão sobre a origem do texto (humana ou automática)."""
from .citations import references, split_citation
from .evidence import NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE

SIGNALS = {
    "referencia_inexistente": "A citação não tem entrada correspondente nas referências da tese.",
    "fonte_nao_trata": "A fonte citada não trata do que a afirmação diz.",
    "fonte_contradiz": "A fonte citada diz o contrário da afirmação.",
    "sem_lastro": "Nenhum trecho da fonte sustenta a afirmação.",
    "biblioteca_contradiz": "A afirmação não tem citação e a biblioteca diz o contrário.",
    "numero_divergente": "Um valor da afirmação difere do valor da fonte.",
    "numero_ausente": "Um valor da afirmação não aparece na fonte.",
}
STRONG = {"referencia_inexistente", "fonte_nao_trata", "fonte_contradiz", "numero_divergente"}


def missing_references(citation, bibliography):
    if not citation or not (bibliography or "").strip():
        return []
    return [piece for piece in split_citation(citation) if not references(piece, bibliography)]


def assess(result, bibliography=""):
    """Return (level, signals): level is "alta", "moderada" or None."""
    verdict, cited = result.get("verdict"), result.get("citation_status") != "sem citação"
    signals = []
    if cited and missing_references(result.get("citation"), bibliography):
        signals.append("referencia_inexistente")
    if cited and verdict == OUTSIDE_SCOPE:
        signals.append("fonte_nao_trata")
    if verdict == "contraditória":
        signals.append("fonte_contradiz" if cited else "biblioteca_contradiz")
    if cited and verdict == "não sustentada":
        signals.append("sem_lastro")
    if result.get("numeric_conflicts"):
        signals.append("numero_divergente")
    if result.get("numbers_to_review") and verdict not in {"sustentada", NO_REFERENCE, SOURCE_UNAVAILABLE}:
        signals.append("numero_ausente")
    if not signals:
        return None, []
    strong = STRONG.intersection(signals) or len(signals) > 1
    return ("alta" if strong else "moderada"), signals


def flag(result, bibliography=""):
    level, signals = assess(result, bibliography)
    return {**result, "hallucination_risk": level,
            "hallucination_signals": [{"code": code, "label": SIGNALS[code]} for code in signals]}

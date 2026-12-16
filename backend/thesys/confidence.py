"""An evidence-based confidence index for a verdict, without a calibration corpus."""
import json
import os
from functools import lru_cache
from pathlib import Path

from .calibration import lookup
from .evidence import NO_REFERENCE, OUTSIDE_SCOPE, SOURCE_UNAVAILABLE


@lru_cache(maxsize=8)
def calibrated(path, stamp, model, revision):
    try:
        data = json.loads(Path(path).read_text())
        if (data["model"], data["revision"]) != (model, revision) or data["sample"] < 150 or data["ece"] > .10:
            return None
        mapping = data["mapping"]
        if mapping and all(0 <= row["probability"] <= 1 and 0 <= row["upper"] <= 100 for row in mapping):
            return mapping
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def extraction_confidence(finding):
    if finding.get("extraction_status") == "localizacao_nao_confirmada":
        return {"score": None, "level": "Vínculo pendente", "factors": ["O intervalo da afirmação não foi validado."]}
    if finding.get("extraction_status") == "trecho_original":
        return {"score": None, "level": "Trecho original", "factors": ["A análise usou o recorte literal após uma falha na extração."]}
    if finding.get("span_ids"):
        return {"score": 100, "level": "Posição confirmada", "factors": ["Os IDs correspondem ao recorte exibido na página."]}
    return {"score": None, "level": "Sem estimativa", "factors": []}


def estimate_confidence(verdict, evidence, *, cited=False, repeated=False, pending=False, extraction_issue=None,
                        independent=False):
    verified = {item["document"] for item in evidence if item.get("document") and item.get("quote")
                and not item.get("review_required")}
    if verdict in {"indeterminada", OUTSIDE_SCOPE, SOURCE_UNAVAILABLE, NO_REFERENCE} or not verified:
        factors = ["A fonte identificada não cobre a afirmação."] if verdict == OUTSIDE_SCOPE else [
            "Evidência insuficiente para estimar a confiança em um julgamento conclusivo."]
        if extraction_issue:
            factors.append("A extração de afirmações encontrou uma pendência técnica.")
        return {"score": None, "level": "insuficiente", "method": "heuristica-v1",
                "factors": factors}

    score = 55
    factors = ["Citação literal localizada na fonte."]
    if cited:
        score += 10
        factors.append("Referência da tese identificada na biblioteca.")
    if repeated:
        score += 15
        factors.append("Classificação confirmada em uma segunda leitura das evidências.")
    if independent:
        score += 10
        factors.append("Um modelo de inferência local, independente do modelo de linguagem, concorda com o veredito.")
    if len(verified) > 1:
        score += 10
        factors.append(f"O julgamento cita {len(verified)} documentos distintos.")
    if verdict == "parcial":
        score -= 10
        factors.append("A evidência sustenta apenas parte da afirmação.")
    if pending:
        score -= 15
        factors.append("Há informações ou valores pendentes de conferência.")
    if any(item.get("retrieval_fallback") for item in evidence):
        score -= 10
        factors.append("A busca usou apenas termos porque um modelo local estava indisponível.")
    if extraction_issue:
        score -= 10
        factors.append("A avaliação usou o trecho original após uma falha na extração das afirmações.")
    method = "heuristica-v1"
    base_score = score
    location = os.environ.get("LLM_VERDICT_CALIBRATION")
    if location:
        try:
            stamp = Path(location).stat().st_mtime_ns
        except OSError:
            stamp = None
        if stamp is not None and (mapping := calibrated(location, stamp, os.environ.get("LLM_MODEL", ""),
                                                         os.environ.get("LLM_MODEL_REVISION", ""))):
            score = round(100 * lookup(mapping, score))
            method = "calibrada-v1"
            factors.append("Índice ajustado com uma amostra revisada e validada para este modelo.")
    return {"score": score, "base_score": base_score, "level": "alta" if score >= 75 else "moderada" if score >= 55 else "baixa",
            "method": method, "factors": factors}

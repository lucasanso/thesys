"""An evidence-based confidence index for a verdict, without a calibration corpus."""


def estimate_confidence(verdict, evidence, *, cited=False, repeated=False, pending=False):
    verified = {item["document"] for item in evidence if item.get("document") and item.get("quote")
                and not item.get("review_required")}
    if verdict == "indeterminada" or not verified:
        return {"score": None, "level": "insuficiente", "method": "heuristica-v1",
                "factors": ["Evidência insuficiente para estimar a confiança em um julgamento conclusivo."]}

    score = 55
    factors = ["Citação literal localizada na fonte."]
    if cited:
        score += 10
        factors.append("Referência da tese identificada na biblioteca.")
    if repeated:
        score += 15
        factors.append("Classificação confirmada em uma segunda leitura da fonte citada.")
    if len(verified) > 1:
        score += 10
        factors.append(f"O julgamento cita {len(verified)} documentos distintos.")
    if verdict == "parcial":
        score -= 10
        factors.append("A evidência sustenta apenas parte da afirmação.")
    if pending:
        score -= 15
        factors.append("Há informações ou valores pendentes de conferência.")
    return {"score": score, "level": "alta" if score >= 75 else "moderada" if score >= 55 else "baixa",
            "method": "heuristica-v1", "factors": factors}

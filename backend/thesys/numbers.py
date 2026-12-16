"""Compare the quantities in a claim with those in its evidence, without a model.

"12%", "12 %", "12 por cento" and "0,12" are the same proportion; "3,5" and "3.5" the same decimal. A claim that
reports 12% against evidence that reports 21% for the same unit is a divergence worth flagging even when the
language model calls the claim supported.
"""
import re

WORD_PERCENT = re.compile(r"\bpor\s*cento\b|\bpercent\b", re.I)
QUANTITY = re.compile(
    r"(?<![\w.,])([+-−]?\d{1,3}(?:[.,\s]\d{3})+(?:[.,]\d+)?|[+-−]?\d+(?:[.,]\d+)?)\s*"
    r"(%|‰|mg/kg|mg/dl|mg|kg|g|µg|mcg|ml|mL|l|mm|cm|m|km|°c|ºc|h|min|anos|years|dias|days|meses|months|semanas|weeks|"
    r"pacientes|patients|participantes|participants|indivíduos|individuals)?(?![\w])", re.I)
CITATION_YEAR = re.compile(r"^(?:19|20)\d{2}$")
UNITS = {"ºc": "°c", "mcg": "µg", "ml": "ml", "years": "anos", "days": "dias", "months": "meses", "weeks": "semanas",
         "patients": "pacientes", "participants": "participantes", "individuals": "indivíduos"}


def readings(raw):
    """Possible numeric values of a written number: "1.200" may be 1200 (pt) or 1.2 (en)."""
    raw = raw.replace("−", "-").replace(" ", "")
    values = set()
    if re.fullmatch(r"[+-]?\d+", raw):
        return {float(raw)}
    for thousands, decimal in ((".", ","), (",", ".")):
        text = raw.replace(thousands, "") if raw.count(thousands) and (raw.count(decimal) or re.search(
            r"\d[" + re.escape(thousands) + r"]\d{3}(?:\D|$)", raw)) else raw
        try:
            values.add(float(text.replace(decimal, ".")))
        except ValueError:
            pass
    return values


def quantities(text, *, skip=""):
    """Extract (values, unit) pairs, ignoring citation years and reference markers."""
    if skip:
        text = text.replace(skip, " ")
    text = WORD_PERCENT.sub("%", text)
    text = re.sub(r"\[[\d,;\s\-–]+\]", " ", text)
    found = []
    for match in QUANTITY.finditer(text):
        number, unit = match[1], (match[2] or "").casefold()
        if CITATION_YEAR.match(number) and not unit:
            continue
        values = readings(number)
        if not values:
            continue
        unit = UNITS.get(unit, unit)
        if unit == "%":
            # A proportion may be written as a fraction in the source.
            values |= {round(value / 100, 6) for value in values}
        found.append((frozenset(round(value, 6) for value in values), unit, match[0].strip()))
    return found


def same(left, right):
    return any(abs(a - b) <= max(1e-6, 0.005 * max(abs(a), abs(b))) for a in left for b in right)


def compare(claim_text, evidence_text, *, citation=""):
    """Return (missing, conflicts): claim quantities absent from the evidence, and those whose unit appears in the
    evidence only with other values."""
    claimed = quantities(claim_text, skip=citation)
    reported = quantities(evidence_text)
    missing, conflicts = [], []
    for values, unit, written in claimed:
        if any(same(values, other) for other, _, _ in reported):
            continue
        missing.append(written)
        alternatives = [text for other, other_unit, text in reported if unit and other_unit == unit]
        if alternatives:
            conflicts.append({"thesis": written, "source": sorted(set(alternatives))[:3]})
    return missing, conflicts

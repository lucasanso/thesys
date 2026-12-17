"""Minimal NCBI E-utilities client (no key: at most 3 requests per second) and JATS helpers for the corpus."""
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
IDCONV = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
_last = [0.0]


def get(url, data=None, tries=6):
    for attempt in range(tries):
        wait = 0.4 - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            body = urllib.parse.urlencode(data).encode() if data else None
            request = urllib.request.Request(url, data=body, headers={"User-Agent": "thesys-benchmark/0.1"})
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read()
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(2 ** attempt)


def esearch(term, retmax=200):
    xml = get(EUTILS + "esearch.fcgi", {"db": "pmc", "term": term, "retmax": retmax})
    return ["PMC" + node.text for node in ET.fromstring(xml).iter("Id")]


def open_access(pmcids):
    """Subset of the given PMCIDs that are in the PMC Open Access subset."""
    found = set()
    ids = [p.removeprefix("PMC") for p in pmcids]
    for start in range(0, len(ids), 150):
        chunk = ids[start:start + 150]
        term = "(" + " OR ".join(f"{i}[uid]" for i in chunk) + ") AND \"open access\"[filter]"
        found |= set(esearch(term, retmax=len(chunk)))
    return found


def to_pmcid(ids):
    """Maps PMIDs and DOIs to PMCIDs (only those that have one)."""
    import json
    out = {}
    ids = list(ids)
    # The service refuses a request that mixes identifier types.
    for kind, group in (("pmid", [i for i in ids if i.isdigit()]), ("doi", [i for i in ids if i.startswith("10.")])):
        for start in range(0, len(group), 150):
            query = {"ids": ",".join(group[start:start + 150]), "idtype": kind, "format": "json",
                     "tool": "thesys-benchmark"}
            try:
                records = json.loads(get(IDCONV + "?" + urllib.parse.urlencode(query), tries=3)).get("records", [])
            except Exception:
                continue
            for record in records:
                if record.get("pmcid") and "errmsg" not in record:
                    out[str(record.get("requested-id", ""))] = record["pmcid"]
    return out


def efetch(pmcids):
    """JATS XML of each article, by PMCID."""
    out = {}
    pmcids = list(pmcids)
    for start in range(0, len(pmcids), 20):
        chunk = pmcids[start:start + 20]
        xml = get(EUTILS + "efetch.fcgi", {"db": "pmc", "id": ",".join(p.removeprefix("PMC") for p in chunk)})
        for article in re.findall(rb"<article[ >].*?</article>", xml, re.S):
            ids = re.findall(rb'<article-id pub-id-type="(?:pmcid|pmc)"[^>]*>(?:PMC)?(\d+)</article-id>', article)
            if ids:
                out["PMC" + ids[0].decode()] = article
    return out


def text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def references(article):
    """Reference list of a JATS article: id -> {pmid, pmcid, doi, surname, year, title}."""
    refs = {}
    for ref in article.iter("ref"):
        entry = {"id": ref.get("id")}
        for pub in ref.iter("pub-id"):
            kind = {"pmid": "pmid", "pmc": "pmcid", "pmcid": "pmcid", "doi": "doi"}.get(pub.get("pub-id-type"))
            if kind and pub.text:
                value = pub.text.strip()
                entry[kind] = ("PMC" + value.removeprefix("PMC")) if kind == "pmcid" else value
        name = ref.find(".//surname")
        year = ref.find(".//year")
        title = ref.find(".//article-title")
        entry.update(surname=text(name), year=text(year)[:4], title=text(title))
        refs[entry["id"]] = entry
    return refs


def citations(article):
    """In-text citations: (sentence, [ref ids]) for each sentence of the body with a bibliographic xref."""
    body = article.find("body")
    out = []
    if body is None:
        return out
    for paragraph in body.iter("p"):
        parts, ids = [], []
        for piece in paragraph.iter():
            if piece.tag == "xref" and piece.get("ref-type") == "bibr":
                ids.extend((piece.get("rid") or "").split())
                parts.append(f"\x00{len(ids)}\x00")
            if piece.text and piece.tag != "xref":
                parts.append(piece.text)
            if piece.tail and piece is not paragraph:
                parts.append(piece.tail)
        joined = " ".join("".join(parts).split())
        if not ids:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", joined):
            marks = [int(m) for m in re.findall(r"\x00(\d+)\x00", sentence)]
            if marks:
                out.append((re.sub(r"\x00\d+\x00", "", sentence).strip(), [ids[m - 1] for m in marks if m <= len(ids)]))
    return out


def metadata(article):
    meta = article.find(".//article-meta")
    authors = [text(c.find("name/surname")) for c in meta.iter("contrib") if c.get("contrib-type") == "author"
               and c.find("name/surname") is not None] if meta is not None else []
    year = next((text(d.find("year")) for d in meta.iter("pub-date") if d.find("year") is not None), "") if meta is not None else ""
    license = text(meta.find(".//license")) if meta is not None else ""
    lic = meta.find(".//license") if meta is not None else None
    href = (lic.get("{http://www.w3.org/1999/xlink}href") or "") if lic is not None else ""
    for ref in (lic.iter("{http://www.niso.org/schemas/ali/1.0/}license_ref") if lic is not None else []):
        href = href or (ref.text or "")
    return {"title": text(meta.find(".//article-title")) if meta is not None else "", "authors": authors,
            "year": year, "journal": text(article.find(".//journal-title")), "license": href or license[:120],
            "subjects": [text(s) for s in article.iter("subject")][:6],
            "lang": article.get("{http://www.w3.org/XML/1998/namespace}lang", "en")}

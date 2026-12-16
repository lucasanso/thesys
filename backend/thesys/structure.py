"""Optional local GROBID enrichment while preserving the page-indexed PDF text."""
import logging
import os
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import httpx

LOG = logging.getLogger(__name__)
TEI = {"tei": "http://www.tei-c.org/ns/1.0"}
MAX_XML = 8_000_000


def value(element):
    return " ".join(" ".join(element.itertext()).split()) if element is not None else ""


def parse_xml(content):
    root = ET.fromstring(content)
    main = root.find("./tei:teiHeader/tei:fileDesc/tei:sourceDesc/tei:biblStruct", TEI)
    info = {}
    if main is not None:
        title = value(main.find("./tei:analytic/tei:title", TEI)) or value(main.find("./tei:monogr/tei:title", TEI))
        authors = "; ".join(value(author) for author in main.findall("./tei:analytic/tei:author/tei:persName", TEI))
        dates = main.findall("./tei:monogr/tei:imprint/tei:date", TEI)
        preferred = [date for date in dates if date.get("type", "").casefold() in {"published", "publication", "issued", "published-online"}]
        years = {date.get("when", "")[:4] for date in preferred or [item for item in dates if not item.get("type")]}
        year = next(iter(years)) if len(years) == 1 else ""
        doi = next((value(el) for el in main.findall(".//tei:idno", TEI) if el.get("type", "").lower() == "doi"), "")
        info = {"title": title[:350], "authors": authors[:350], "year": int(year) if year.isdecimal() else None,
                "doi": doi[:200]}
    refs = []
    for number, entry in enumerate(root.findall(".//tei:text/tei:back//tei:biblStruct", TEI), 1):
        raw = next((value(node) for node in entry.findall("./tei:note", TEI) if node.get("type") == "raw_reference"), "")
        author = "; ".join(value(node) for node in entry.findall(".//tei:author/tei:persName", TEI))
        names = "; ".join(value(node) for node in entry.findall(".//tei:title", TEI))
        date = entry.find(".//tei:date", TEI)
        year = date.get("when", "") if date is not None else ""
        ids = " ".join(value(node) for node in entry.findall(".//tei:idno", TEI))
        structured = " ".join(filter(None, (author, year, names, ids)))
        text = " ".join(filter(None, (raw, structured)))
        if text:
            # GROBID emits the bibliography in reading order, including for numbered styles.
            refs.append(f"[{number}] {text}")
    return {key: val for key, val in info.items() if val}, "\n".join(filter(None, refs))[:280_000]


def enrich(path, document):
    address = os.environ.get("GROBID_URL", "").rstrip("/")
    if not address:
        return {}, ""
    url = urlsplit(address)
    if url.scheme not in {"http", "https"} or url.hostname not in {"grobid", "127.0.0.1", "::1", "localhost"} or url.username:
        LOG.warning("Ignored non-local GROBID configuration document=%s", document)
        return {}, ""
    try:
        with path.open("rb") as source, httpx.stream(
            "POST", address + "/api/processFulltextDocument",
            files={"input": ("document.pdf", source, "application/pdf")},
            data={"includeRawCitations": "1", "consolidateCitations": "0", "consolidateHeader": "0"},
            timeout=80, trust_env=False,
        ) as response:
            response.raise_for_status()
            content = bytearray()
            for part in response.iter_bytes():
                if len(content) + len(part) > MAX_XML:
                    raise ValueError("GROBID XML size")
                content.extend(part)
        return parse_xml(bytes(content))
    except (ET.ParseError, ValueError, OSError, httpx.HTTPError) as failure:
        LOG.warning("GROBID unavailable document=%s type=%s", document, type(failure).__name__)
        return {}, ""

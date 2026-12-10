"""Look up public bibliographic metadata on demand by DOI."""
import re
import unicodedata
from urllib.parse import quote

import httpx

DOI = re.compile(r"10\.\d{4,9}/\S+", re.I)
BASE_URL = "https://api.crossref.org/works/"


class CrossrefUnavailable(RuntimeError):
    pass


def first_text(values):
    if isinstance(values, list):
        return next((value.strip()[:350] for value in values if isinstance(value, str) and value.strip()), "")
    return ""


def publication_year(item):
    for field in ("issued", "published-print", "published-online", "published"):
        dates = item.get(field)
        if isinstance(dates, dict):
            parts = dates.get("date-parts")
            if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
                year = parts[0][0]
                if type(year) is int and 1000 <= year <= 2200:
                    return year
    return None


def author_text(authors):
    names = []
    for person in authors:
        if not isinstance(person, dict):
            continue
        name = " ".join(person[key] for key in ("given", "family") if isinstance(person.get(key), str)).strip()
        if not name and isinstance(person.get("name"), str):
            name = person["name"].strip()
        if name:
            names.append(name)
    return "; ".join(names)


def comparable(value):
    normalized = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(char for char in normalized if char.isalnum())


def lookup(doi, library):
    if len(doi) > 200 or not DOI.fullmatch(doi):
        raise ValueError("Cadastre um DOI válido para consultar o Crossref.")
    try:
        response = httpx.get(BASE_URL + quote(doi, safe=""), timeout=8,
                             headers={"Accept": "application/json", "User-Agent": "Thesys/0.1"})
        if response.status_code == 404:
            return {"status": "not_found", "doi": doi}
        response.raise_for_status()
        item = response.json()["message"]
        remote_doi = item.get("DOI")
        if not isinstance(remote_doi, str) or remote_doi.casefold() != doi.casefold():
            raise ValueError("DOI divergente na resposta do Crossref.")
        authors = item.get("author")
        fields = {
            "title": first_text(item.get("title")),
            "authors": author_text(authors) if isinstance(authors, list) else "",
            "year": publication_year(item),
        }
        comparison = []
        for key, remote in fields.items():
            local = library.get(key)
            if not remote:
                state = "unavailable"
            elif not local:
                state = "missing"
            else:
                state = "match" if comparable(local) == comparable(remote) else "different"
            comparison.append({"field": key, "local": local, "registered": remote, "state": state})
        return {"status": "found", "doi": remote_doi, "comparison": comparison}
    except (httpx.HTTPError, KeyError, ValueError, AttributeError, TypeError) as error:
        raise CrossrefUnavailable("O Crossref não respondeu com dados verificáveis. Tente novamente mais tarde.") from error

"""Chooses the citing documents of the external corpus (R-01) and writes the versioned id list ids.json.

A citing document qualifies when it is in the PMC Open Access subset with a CC licence and at least 70% of the
works in its reference list are themselves open access in PMC, so that every citation can be checked against the
full text of the cited work. Areas come from fixed queries; the choice is deterministic for a given PMC snapshot.
"""
import json, os, sys, xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(__file__))
import ncbi

AREAS = {
    "saude": 'sarcopenia OR "muscle strength" OR frailty',
    "educacao": '"medical education" OR "nursing education" OR "health education"',
    "engenharia": '"biomedical engineering" OR "wearable sensor" OR "medical device"',
    "ciencias_sociais": '"social determinants of health" OR "health inequalities" OR "health policy"',
    "exatas": '"mathematical model" OR "statistical methods" OR bioinformatics',
}
FILTER = ' AND "open access"[filter] AND "cc by license"[filter] AND review[pt] AND 2012:2025[pdat]'
PER_AREA = int(os.environ.get("PER_AREA", "8"))
# R-01 asks for 70%; PMC alone rarely reaches it, so the threshold is configurable (citations to closed works
# become "fonte não disponível" cases). The value used is recorded in ids.json.
MIN_COVERAGE = float(os.environ.get("MIN_COVERAGE", "0.7"))
here = os.path.dirname(os.path.abspath(__file__))
chosen, seen = [], set()
for area, query in AREAS.items():
    candidates = [p for p in ncbi.esearch(f"({query}){FILTER}", retmax=int(os.environ.get("CANDIDATES", "60")))
                  if p not in seen]
    articles = ncbi.efetch(candidates)
    scored = []
    for pmcid in candidates:
        if pmcid not in articles:
            continue
        root = ET.fromstring(articles[pmcid])
        refs = ncbi.references(root)
        cites = ncbi.citations(root)
        if not 15 <= len(refs) <= 150 or len(cites) < 20:
            continue
        keys = {r.get("pmcid") or r.get("pmid") or r.get("doi") for r in refs.values()} - {None}
        mapped = {k: k for k in keys if k.startswith("PMC")}
        mapped |= ncbi.to_pmcid([k for k in keys if not k.startswith("PMC")])
        oa = ncbi.open_access(set(mapped.values()))
        coverage = len(oa) / len(refs)
        scored.append((coverage, pmcid, sorted(oa), len(refs), len(cites)))
        print(area, pmcid, f"{coverage:.0%}", len(refs), len(cites), flush=True)
    scored.sort(reverse=True)
    for coverage, pmcid, oa, nrefs, ncites in [s for s in scored if s[0] >= MIN_COVERAGE][:PER_AREA]:
        meta = ncbi.metadata(ET.fromstring(articles[pmcid]))
        chosen.append({"pmcid": pmcid, "area": area, "coverage": round(coverage, 3), "references": nrefs,
                       "citations": ncites, "cited": oa, "first_author": (meta["authors"] or [""])[0],
                       "journal": meta["journal"], "year": meta["year"]})
        seen.add(pmcid)
json.dump({"version": 1, "source": "PMC Open Access subset (E-utilities)", "min_coverage": MIN_COVERAGE,
           "documents": chosen},
          open(os.path.join(here, "ids.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
cited = {c for d in chosen for c in d["cited"]}
print("citantes", len(chosen), "por area", {a: sum(d["area"] == a for d in chosen) for a in AREAS},
      "obras citadas", len(cited), "citacoes", sum(d["citations"] for d in chosen))

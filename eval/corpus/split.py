"""R-02: splits the corpus into tuning and validation by citing document and by area.

- One whole area (HOLDOUT_AREA, default "exatas") goes to validation only, to measure generalisation.
- The other citing documents are grouped so that no journal or first-author surname crosses sides, then the
  groups are assigned alternately in a fixed hash order (deterministic, no randomness).
- A cited work cited by documents on both sides is kept only on the tuning side; validation cases never use it.
Writes split.json (ids only, versioned). The validation case file itself is encrypted by cases.py.
"""
import hashlib, json, os

here = os.path.dirname(os.path.abspath(__file__))
HOLDOUT = os.environ.get("HOLDOUT_AREA", "exatas")
# Contamination: validation keeps only documents published after the judge model's training cutoff (year).
JUDGE_CUTOFF = int(os.environ.get("JUDGE_CUTOFF", "2025"))


def surname(name):
    return name.strip().split()[-1].casefold() if name.strip() else ""


def build(documents):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for doc in documents:
        for key in ("journal:" + doc["journal"].casefold(), "author:" + surname(doc["first_author"])):
            if key.split(":", 1)[1]:
                parent[find(key)] = find("doc:" + doc["pmcid"])
        find("doc:" + doc["pmcid"])
    groups = {}
    for doc in documents:
        groups.setdefault(find("doc:" + doc["pmcid"]), []).append(doc)
    tuning, validation = [], []
    holdout = {find("doc:" + d["pmcid"]) for d in documents if d["area"] == HOLDOUT}
    order = sorted(groups, key=lambda g: hashlib.sha256(g.encode()).hexdigest())
    excluded = []
    for index, group in enumerate(order):
        members = groups[group]
        side = validation if group in holdout or index % 3 == 2 else tuning
        if side is validation and any(int((d.get("year") or "0")[:4] or 0) <= JUDGE_CUTOFF for d in members):
            # Too old for validation (the judge may have read it); it is still useful for tuning.
            if group in holdout:
                # Kept in validation but flagged: reported apart from the clean (post-cutoff) validation.
                excluded.extend(d["pmcid"] for d in members)
            else:
                side = tuning
        side.extend(d["pmcid"] for d in members)
    cited_tuning = {c for d in documents if d["pmcid"] in tuning for c in d["cited"]}
    return {"holdout_area": HOLDOUT, "judge_cutoff": JUDGE_CUTOFF, "validation_pre_cutoff": sorted(excluded),
            "tuning": sorted(tuning), "validation": sorted(validation),
            "shared_cited_kept_in_tuning": sorted({c for d in documents if d["pmcid"] in validation
                                                    for c in d["cited"]} & cited_tuning)}


if __name__ == "__main__":
    documents = json.load(open(os.path.join(here, "ids.json"), encoding="utf-8"))["documents"]
    result = build(documents)
    json.dump(result, open(os.path.join(here, "split.json"), "w", encoding="utf-8"), indent=1)
    print("ajuste", len(result["tuning"]), "validacao", len(result["validation"]),
          "obras citadas compartilhadas (ficam no ajuste)", len(result["shared_cited_kept_in_tuning"]))

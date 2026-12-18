"""R-01: rebuilds the corpus from ids.json and checks every file against hashes.json.

Files come from the PMC Article Datasets bucket on AWS (pmc-oa-opendata), which serves the publisher PDF and the
JATS XML of each open access article under a fixed version (PMCxxxx.N). The first build records the version and
SHA-256 of each file in hashes.json (versioned); later builds download the same version and fail on any mismatch.
Data goes to eval/corpus/data/ (not in git).   Usage: python build.py [--verify-only]
"""
import concurrent.futures, hashlib, json, os, re, sys, urllib.request

here = os.path.dirname(os.path.abspath(__file__))
BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"
DATA = os.path.join(here, "data")
HASHES = os.path.join(here, "hashes.json")


def fetch(url):
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "thesys-benchmark/0.1"}),
                                        timeout=120) as response:
                return response.read()
        except Exception:
            if attempt == 4:
                raise


def latest_version(pmcid):
    listing = fetch(f"{BUCKET}?list-type=2&prefix={pmcid}.&max-keys=50").decode()
    versions = sorted({int(v) for v in re.findall(rf"<Key>{pmcid}\.(\d+)/", listing)})
    return f"{pmcid}.{versions[-1]}" if versions else None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def get_one(pmcid, known):
    version = known.get("version") or latest_version(pmcid)
    if not version:
        return pmcid, None, "ausente no bucket"
    record, problems = {"version": version}, []
    for ext in ("xml", "pdf", "json"):
        path = os.path.join(DATA, ext, f"{pmcid}.{ext}")
        if os.path.exists(path):
            data = open(path, "rb").read()
        else:
            try:
                data = fetch(f"{BUCKET}{version}/{version}.{ext}")
            except Exception:
                if ext == "pdf":
                    problems.append("sem PDF")
                    continue
                raise
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").write(data)
        record[ext] = sha(data)
        if known.get(ext) and known[ext] != record[ext]:
            problems.append(f"hash divergente em {ext}")
    return pmcid, record, "; ".join(problems)


def main():
    ids = json.load(open(os.path.join(here, "ids.json"), encoding="utf-8"))["documents"]
    wanted = sorted({d["pmcid"] for d in ids} | {c for d in ids for c in d["cited"]})
    hashes = json.load(open(HASHES)) if os.path.exists(HASHES) else {}
    failures = {}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for count, (pmcid, record, problem) in enumerate(pool.map(lambda p: get_one(p, hashes.get(p, {})), wanted), 1):
            if record:
                hashes.setdefault(pmcid, record)
            if problem:
                failures[pmcid] = problem
            if count % 50 == 0:
                print(count, "/", len(wanted), flush=True)
    json.dump(dict(sorted(hashes.items())), open(HASHES, "w"), indent=0)
    print("arquivos", len(wanted), "com problema", len(failures))
    for pmcid, problem in list(failures.items())[:20]:
        print(" ", pmcid, problem)
    sys.exit(1 if any("hash" in p for p in failures.values()) else 0)


if __name__ == "__main__":
    main()

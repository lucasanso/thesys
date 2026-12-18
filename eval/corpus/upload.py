"""R-01: imports the cited works of the corpus into Thesys through the public API, like the web client.

A project holds at most 200 library PDFs (api.MAX_LIBRARY_PDFS), so the citing documents are grouped, per side of
the split, into projects of up to 200 cited works: tuning and validation never share a project. The grouping is
deterministic (ids.json order) and saved in data/projects.json, which run_corpus.py reads.
Usage: python upload.py http://127.0.0.1:8080 ../../.env
"""
import json, os, sys, time, urllib.error, urllib.request, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
BASE = sys.argv[1].rstrip("/") + "/api"
users = next(l.split("=", 1)[1].strip() for l in open(sys.argv[2], encoding="utf-8") if l.startswith("THESYS_USERS="))
TOKEN = next(iter(json.loads(users.strip("'\"")).values()))
LIMIT = 200
BATCH = 40


def call(method, path, body=None, headers=None, data=None):
    headers = {"Authorization": "Bearer " + TOKEN, **(headers or {})}
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    request = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.loads(response.read() or b"null")


def groups():
    ids = json.load(open(os.path.join(HERE, "ids.json"), encoding="utf-8"))["documents"]
    split = json.load(open(os.path.join(HERE, "split.json"), encoding="utf-8"))
    blocked = set(split.get("shared_cited_kept_in_tuning", []))
    available = {name[:-4] for name in os.listdir(os.path.join(DATA, "pdf"))}
    out = []
    for side, members in (("ajuste", split["tuning"]), ("validacao", split["validation"])):
        members = set(members)
        current = None
        for doc in ids:
            if doc["pmcid"] not in members:
                continue
            works = {c for c in doc["cited"] if c in available and not (side == "validacao" and c in blocked)}
            if current is None or len(current["works"] | works) > LIMIT:
                current = {"name": f"Corpus R-01 · {side} · {sum(g['side'] == side for g in out) + 1:02d}",
                           "side": side, "citing": [], "works": set()}
                out.append(current)
            current["citing"].append(doc["pmcid"])
            current["works"] |= works
    return out


def wait_queue(project, depth):
    while True:
        docs = [d for d in call("GET", f"/projects/{project}/documents") if d.get("kind") == "article"]
        if sum(d["status"] in {"queued", "running"} for d in docs) <= depth:
            return docs
        time.sleep(10)


def main():
    path = os.path.join(DATA, "projects.json")
    # Existing projects are found by name, so a rerun never creates duplicates.
    saved = {p["name"]: p for p in call("GET", "/projects") if p.get("name", "").startswith("Corpus R-01")}
    plan = groups()
    for group in plan:
        group["works"] = sorted(group["works"])
    for group in plan:
        group["id"] = saved.get(group["name"], {}).get("id")
        if not group["id"]:
            group["id"] = call("POST", "/projects", {"name": group["name"]})["id"]
            call("PATCH", f"/projects/{group['id']}", {"consent": True})
        json.dump(plan, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("projetos", len(plan), "obras", sum(len(g["works"]) for g in plan), flush=True)
    for group in plan:
        done = {d["name"] for d in wait_queue(group["id"], 10 ** 6)}
        pending = [w for w in group["works"] if w + ".pdf" not in done]
        print(group["name"], "faltam", len(pending), flush=True)
        for start in range(0, len(pending), BATCH):
            # Keep the queue fed (the worker extracts ahead), without piling up more than two batches.
            wait_queue(group["id"], BATCH)
            boundary = uuid.uuid4().hex
            parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="kind"\r\n\r\narticle\r\n'.encode()]
            for work in pending[start:start + BATCH]:
                content = open(os.path.join(DATA, "pdf", work + ".pdf"), "rb").read()
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{work}.pdf"\r\n'
                             "Content-Type: application/pdf\r\n\r\n".encode() + content + b"\r\n")
            parts.append(f"--{boundary}--\r\n".encode())
            for attempt in range(60):
                try:
                    call("POST", f"/projects/{group['id']}/documents", data=b"".join(parts),
                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
                    break
                except urllib.error.HTTPError as error:
                    if error.code != 409:
                        print("erro", error.code, error.read()[:300], flush=True)
                        break
                    time.sleep(15)
            print(time.strftime("%H:%M:%S"), group["name"], "enviados", start + len(pending[start:start + BATCH]), flush=True)
    for group in plan:
        docs = wait_queue(group["id"], 0)
        print(group["name"], {s: sum(d["status"] == s for d in docs) for s in ("ready", "failed")}, flush=True)


if __name__ == "__main__":
    main()

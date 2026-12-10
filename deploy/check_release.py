"""Verify the packaged web proxy, API authentication and document worker."""
import json
import os
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    base = os.environ.get("THESYS_SMOKE_URL", "http://127.0.0.1:8080").rstrip("/")
    token = os.environ["THESYS_SMOKE_TOKEN"]
    deadline = time.monotonic() + 30
    while True:
        try:
            with urlopen(base + "/api/health", timeout=5) as response:
                assert json.load(response) == {"status": "ok"}
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)

    with urlopen(base, timeout=5) as response:
        assert b"<title>Thesys" in response.read()
    try:
        with urlopen(base + "/api/projects", timeout=5):
            raise AssertionError("O proxy aceitou uma solicitação sem token.")
    except HTTPError as error:
        assert error.code == 401

    def api(path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(base + "/api" + path, data=data,
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    project = api("/projects", {"name": "Validação dos contêineres"})["id"]
    path = "/projects/" + project
    document = api(path + "/text", {"name": "Tese sintética", "text": "Trecho para verificar o worker."})["id"]
    for _ in range(30):
        row = next(item for item in api(path + "/documents") if item["id"] == document)
        if row["status"] == "ready":
            print("Frontend, autenticação e processamento de texto validados.")
            return
        assert row["status"] != "failed", row
        time.sleep(1)
    raise AssertionError("O worker não concluiu o processamento do texto no prazo.")


if __name__ == "__main__":
    main()

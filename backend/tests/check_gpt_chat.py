"""Check one small GPT-5 nano request through the running Thesys API and worker."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from thesys.db import db


def main():
    provider = urlsplit(os.environ.get("LLM_BASE_URL", ""))
    model = "gpt-5-nano"
    if (provider.scheme, provider.hostname, os.environ.get("LLM_MODEL")) != ("https", "api.openai.com", model):
        raise SystemExit("Configure a API e o worker para usar o GPT-5 nano pela OpenAI antes do teste.")
    if not os.environ.get("LLM_API_KEY"):
        raise SystemExit("A API do Thesys ainda não recebeu a chave da OpenAI.")

    users = json.loads(os.environ.get("THESYS_USERS", "{}"))
    username = os.getenv("THESYS_TEST_USER", "pesquisador")
    token = users.get(username)
    if not token:
        raise SystemExit("Informe em THESYS_TEST_USER o nome de um usuário configurado no .env.")
    port = int(os.getenv("THESYS_TEST_API_PORT", "8002"))
    base = f"http://127.0.0.1:{port}"
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "application/json"}

    def request(path, *, method="GET", payload=None, extra_headers=None):
        data = None if payload is None else json.dumps(payload).encode()
        with urlopen(Request(base + path, data=data, method=method, headers={**headers, **(extra_headers or {})}),
                     timeout=10) as response:
            return json.load(response)

    project = request("/projects", method="POST", payload={"name": "Teste rápido do GPT-5 nano"})["id"]
    path = "/projects/" + project
    print("Projeto de teste:", project, flush=True)
    request(path, method="PATCH", payload={"consent": True})
    chat = path + "/chat"
    job = request(chat, method="POST", payload={"question": "Responda apenas com a palavra PRONTO."},
                  extra_headers={"Prefer": "respond-async", "Idempotency-Key": uuid4().hex})["job"]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = request(f"{chat}/jobs/{job}")
        if result["status"] not in {"queued", "running"}:
            break
        time.sleep(1)
    else:
        raise SystemExit("A pergunta segue em aberto. Consulte o projeto de teste e os logs do worker.")

    answer = (result.get("response") or {}).get("text", "")
    with db() as conn:
        usage = conn.execute("""SELECT count(*) calls, coalesce(sum(input),0) input, coalesce(sum(output),0) output,
                                       coalesce(sum(cost),0) cost FROM usage
                                WHERE run=? AND provider='api.openai.com' AND model=? AND status='recorded'""",
                             (job, model)).fetchone()
    if result["status"] != "completed" or not usage["calls"] or answer.strip().strip(".").casefold() != "pronto":
        raise SystemExit("GPT-5 nano não confirmado. Resposta do Thesys: " + (answer or result.get("error") or result["status"]))
    print(f"GPT-5 nano confirmado. {usage['calls']} chamada(s) registrada(s), "
          f"{usage['input']} tokens de entrada, {usage['output']} de saída, US$ {usage['cost']:.8f}.")


if __name__ == "__main__":
    try:
        main()
    except HTTPError as failure:
        raise SystemExit(f"A API local do Thesys respondeu HTTP {failure.code}.") from None
    except URLError as failure:
        raise SystemExit(f"Falha de conexão com a API local do Thesys: {failure.reason}") from None

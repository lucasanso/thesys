"""R-02: keeps the validation cases encrypted; only the release command reads them, and every read is logged.

    python release.py seal              encrypts data/cases-validation.json to data/cases-validation.enc and
                                        removes the plain file (AES-256-CBC with PBKDF2, via the openssl CLI)
    python release.py open <dest.json>  decrypts to dest.json for one release run and appends the read, with the
                                        commit under test, to docs/resultados/leituras-validacao.log

The key comes from BENCH_VALIDATION_KEY (put it in .env, never in git).
"""
import datetime, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
PLAIN = os.path.join(HERE, "data", "cases-validation.json")
SEALED = os.path.join(HERE, "data", "cases-validation.enc")
LOG = os.path.join(REPO, "docs", "resultados", "leituras-validacao.log")


def openssl(*args):
    key = os.environ.get("BENCH_VALIDATION_KEY")
    if not key:
        sys.exit("Defina BENCH_VALIDATION_KEY.")
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "env:BENCH_VALIDATION_KEY",
                    *args], check=True)


def main():
    if sys.argv[1:2] == ["seal"]:
        openssl("-salt", "-in", PLAIN, "-out", SEALED)
        os.remove(PLAIN)
        print("validação cifrada em", SEALED)
    elif sys.argv[1:2] == ["open"] and len(sys.argv) == 3:
        openssl("-d", "-in", SEALED, "-out", sys.argv[2])
        commit = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", REPO, "status", "--porcelain", "backend"], capture_output=True,
                               text=True).stdout.strip()
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ} commit={commit}"
                      f"{'+alterações' if dirty else ''} destino={os.path.basename(sys.argv[2])}\n")
        print("leitura registrada em", LOG)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

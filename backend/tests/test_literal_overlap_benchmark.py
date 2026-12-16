"""Annotated generated cases covering each textual-overlap outcome in SQLite."""
from collections import Counter

from thesys import db
from thesys.literal_overlap import all_matches, excluded_sources

PASSAGES = (
    "A equipe realizou visitas domiciliares semanais para acompanhar as famílias durante o processo de recuperação "
    "e registrou em cada encontro os resultados observados pelos profissionais de enfermagem em três bairros do município",
    "Os pesquisadores analisaram amostras de solo das margens do rio durante quatro períodos de chuva e compararam "
    "a concentração de minerais entre áreas próximas e distantes de estradas pavimentadas na região montanhosa",
    "O estudo recrutou voluntários de seis escolas para investigar padrões de leitura silenciosa em estudantes adultos "
    "que receberam treinamento supervisionado e responderam questionários após o encerramento das sessões de acompanhamento",
)

KINDS = {
    "copy": "coincidencia_extensa", "edited": "coincidencia_extensa", "quoted": "citacao_direta_marcada",
    "block": "citacao_direta_marcada", "credited": "citacao_literal_com_credito", "stock": "linguagem_padrao",
    "caption": None, "self": None, "original": None, "paraphrase": None,
}


def add_document(conn, key, text, *, kind="article", sha=None, metadata=None):
    conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status,metadata)
                    VALUES (?,'test',?,'pdf',?,?,'ready',?)""", (key, kind, key, sha or key, db.dump(metadata or {})))
    conn.execute("INSERT INTO pages VALUES (?,1,?,NULL,0)", (key, text))
    conn.execute("INSERT INTO chunks VALUES (?,?,1,'',0,?,?)", (key, key, len(text), text))
    conn.execute("INSERT INTO lexical VALUES (?,'test',?)", (key, text))


def test_annotated_literal_overlap_benchmark(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    db.initialize()
    outcomes = Counter()
    with db.db() as conn:
        conn.execute("INSERT INTO projects(id,owner,name) VALUES ('test','fixture','Fixture')")
        for index, phrase in enumerate(PASSAGES):
            for edition in range(7):
                suffix = f"{index}-{edition}"
                passage = f"{phrase} quando executaram o protocolo experimental da edição {edition} do projeto"
                source = f"article-{suffix}"
                add_document(conn, source, passage)
                for sibling in range(3):
                    add_document(conn, f"standard-{sibling}-{suffix}", passage)
                add_document(conn, f"target-{suffix}", passage, kind="thesis", sha=source)
    for index, phrase in enumerate(PASSAGES):
        for edition in range(7):
            suffix = f"{index}-{edition}"
            passage = f"{phrase} quando executaram o protocolo experimental da edição {edition} do projeto"
            source = f"article-{suffix}"
            for kind, expected in KINDS.items():
                text = passage
                spans = {}
                library = [source]
                credited = kind in {"quoted", "block", "credited"}
                if kind == "edited":
                    text = passage.replace("experimental", "observacional")
                elif kind == "quoted":
                    text = f'“{text}” (Silva, 2023).'
                elif kind == "block":
                    spans["overlap_quotes"] = [(0, len(text))]
                elif kind == "caption":
                    text = f"Figura 4. {text}"
                    spans["overlap_excluded"] = [(0, len(text))]
                elif kind == "stock":
                    library = [f"standard-{sibling}-{suffix}" for sibling in range(3)]
                elif kind == "self":
                    blocked = excluded_sources("test", f"target-{suffix}", library)
                    assert blocked and blocked[0]["reason"] == "hash"
                    library = [key for key in library if key not in {item["document"] for item in blocked}]
                elif kind == "original":
                    text = "A observação astronômica terminou cedo e possivelmente será retomada quando o céu estiver limpo."
                elif kind == "paraphrase":
                    text = "Em cada etapa do projeto, a equipe voltou ao campo para registrar o funcionamento do protocolo."
                rows = all_matches("test", {"text": text, **spans}, library, lambda *_: [source] if credited else [])
                risk = any(item["risk"] for item in rows)
                if expected is not None:
                    assert any(row["type"] == expected for row in rows), (kind, text, rows)
                outcomes[kind, risk] += 1
    tp = outcomes["copy", True] + outcomes["edited", True]
    negatives = set(KINDS) - {"copy", "edited"}
    fp = sum(outcomes[kind, True] for kind in negatives)
    assert tp / (tp + fp) >= .95
    assert tp / sum(outcomes[kind, label] for kind in ("copy", "edited") for label in (True, False)) >= .95
    assert all(outcomes[kind, True] / (outcomes[kind, True] + outcomes[kind, False]) <= .02 for kind in negatives)
    assert outcomes.total() >= 200

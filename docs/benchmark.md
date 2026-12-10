# Benchmark científico

Anote pelo menos 100 afirmações e use códigos de artigo ou capítulo para separar os conjuntos de ajuste e teste. Inclua todas as classes e tipos de divergência previstos na especificação. Registre referências ausentes, obtenha dois pareceres quando possível e resolva as discordâncias antes de consultar a predição. Faça o benchmark no armazenamento do ambiente de teste.

Depois de auditar a amostra, exporte JSON. Monte um arquivo com `audit` igual ao ID da execução e uma lista `cases` como no exemplo fictício.

```json
{
  "audit": "id-da-auditoria",
  "cases": [
    {
      "group": "artigo-001",
      "language": "pt",
      "type": "número",
      "claim": "O grupo registrou crescimento de 12%.",
      "claim_id": "id-da-afirmacao-na-exportacao",
      "verdict": "parcial",
      "cited_documents": ["id-do-artigo-no-projeto"],
      "evidence": [{"document": "id-do-artigo-no-projeto", "page": 3}]
    }
  ]
}
```

Use páginas físicas do PDF. Inclua casos sem fonte ou trecho anotado com `evidence: []`. Se a extração tiver omitido uma afirmação, deixe `claim_id` ausente. O relatório conta a predição ausente como erro para a classe anotada. Agrupe por artigo ou capítulo para o bootstrap e use os mesmos casos ao comparar modelos.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json
```

O relatório traz Recall@20 de páginas anotadas, macro-F1 das classes representadas e precisão de alertas de contradição, com suporte e intervalo de 95% por bootstrap de grupos. A relevância semântica de cada trecho, segurança, disponibilidade e desempenho operacional exigem verificações distintas.

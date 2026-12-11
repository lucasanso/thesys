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

Para começar a partir das correções humanas já registradas em uma auditoria, exporte-as como anotações. A opção `--max-fallback 0.02` faz o comando falhar se mais de 2% da amostra tiverem passado pelo fallback.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO --from-reviews ID_DA_AUDITORIA > anotacoes.json
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json --max-fallback 0.02
```

A saída inclui acurácia observada e tamanho da amostra por faixa de confiança. O índice em produção continua heurístico até a validação em um conjunto representativo separado. Inclua afirmações omitidas pelo modelo no conjunto de referência e confira as anotações importadas antes de calcular as métricas.

O relatório traz Recall@8 e Recall@20 de páginas anotadas, macro-F1 das classes representadas e precisão de alertas de contradição, com suporte e intervalo de 95% por bootstrap de grupos. A relevância semântica de cada trecho, segurança, disponibilidade e desempenho operacional exigem verificações distintas.

## Piloto com o pesquisador

1. Separe dois capítulos com as fontes disponíveis na biblioteca. Registre o tempo manual em um trecho equivalente.
2. Confira o orçamento e a prévia das referências em Análise profunda. Compare a estimativa com o custo registrado ao concluir.
3. Registre **Concordo** ou **Discordo** em cada veredito. Marque a presença da fonte e registre o veredito corrigido quando possível.
4. Em **Medições do piloto**, informe tempos, citações conferidas, custo máximo e satisfação. As metas aparecem ao lado de cada medida.
5. Monte de 150 a 200 afirmações aprovadas pelo pesquisador, com grupos independentes. Confira todas as classes, dê atenção a falsos «sustentada» e inclua afirmações que a extração omitiu.

Para ajustar o índice, use o comando a seguir com a mesma configuração de modelo e revisão da auditoria. O ajuste separa grupos inteiros para validação e falha se o ECE do conjunto separado exceder 0,10. Com o arquivo aprovado, configure seu caminho em `LLM_VERDICT_CALIBRATION` no backend e no worker. Mantenha os dados do pesquisador no armazenamento aprovado para o piloto.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json --calibrate > calibracao.json
```

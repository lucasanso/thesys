# Ambiente de teste

- Máquina: GitHub Codespaces, 4 CPUs, 15 GB de RAM, sem GPU.
- Serviços: api, worker e web (docker compose), Qdrant v1.15.5, SQLite em WAL.
- Modelos: LLM `gpt-4o-mini`; embeddings `BAAI/bge-m3`; reranker `BAAI/bge-reranker-v2-m3-int8`; OCR ligado; GROBID desligado.
- Orçamento de LLM do ambiente: US$ 1 (gasto acumulado antes dos testes: US$ 0,16 em 191 chamadas). Nenhuma chamada de LLM foi feita nestes testes.
- Referência: `develop` em `78ce383`. Correções: branch `test/analise-profunda-dados-reais`.
- As medições usaram uma cópia do volume de dados. O reindex final foi aplicado no volume real, depois de um backup dos volumes de dados e de vetores (fora do git).

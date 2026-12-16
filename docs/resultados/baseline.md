# Linha de base e resultado (sem LLM)

Medido sobre os 103 marcadores autor-data da tese em PDF. "Correto" quer dizer que o sobrenome citado aparece na primeira página do artigo escolhido. Ao conferir as referências, cerca de 81 das obras citadas estão na biblioteca; 81 de 103 é, portanto, o teto honesto.

| Métrica | Antes (`78ce383`) | Depois | Tolerância do plano |
|---|---|---|---|
| Citações localizadas, com a lista de referências | 4 / 103 | 59 / 103 | — |
| Citações localizadas, sem a lista | 3 / 103 | 46 / 103 | — |
| Vínculos com o artigo errado (proxy) | 1 | 1 (58 de 59 corretos) | 0 vínculo errado novo |
| Ambíguas | — | 2 | — |
| citation_benchmark: resolução / vínculo / erro / segmentação | 100% / 100% / 0% / 100% | 100% / 100% / 0% / 100% | sem perda |
| pytest | 177 passed, 1 skipped | 190 passed, 1 skipped | mesmo skip |
| Artigos com extração de PDF falhando | 2 | 0 | — |
| Artigos com menos de 50% das páginas indexadas | 6 | 0 (no chunker atual) | — |

## Índice

| Item | Antes | Depois |
|---|---|---|
| Trechos que o chunker atual gera para os 188 artigos | — | cerca de 8.700 |
| Trechos no índice de produção | 4.161 | 5.289 (reindex parcial, em andamento) |
| PDFs com metadados recalculados | — | 189 de 189, 0 falhas |

O reindex de produção foi pausado para os testes do pesquisador e retoma de onde parou. Ele usa 1 thread de embedding por padrão (`ONNX_THREADS` = CPUs / `AUDIT_CONCURRENCY`); para reindexar, use `ONNX_THREADS` igual ao número de CPUs.

## O que não foi medido

As métricas de classificação (precisão de sustentada e contraditória, macro-F1), Hit@3, Recall@20 e os tempos F1–F9 dependem de um conjunto ouro revisado pelo pesquisador e de orçamento de LLM. A base tem 0 revisões e o orçamento é de US$ 1, então essas metas ficam **em aberto** e são reportadas aqui, sem números inventados.

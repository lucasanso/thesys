# Matriz de cobertura (seção 4 do plano)

Só as linhas medidas nestes testes têm um estado. As demais exigem julgamento por LLM ou um conjunto ouro e ficam como **não medido**.

| # | Estado | Esperado | Obtido |
|---|---|---|---|
| S1 | ✅ | A bibliografia começa na seção real | Benchmark de segmentação 100%; a lista numerada falsa foi corrigida (P2) |
| S10 | ✅ | Tabela não quebra a extração | P6 |
| S11 | ⚠️ | Material em pt e en | Extração de metadados testada nos dois idiomas; a tradução da consulta não foi medida |
| C1 | ✅ | Autor-data localizada | 59 de 103 localizadas, contra 4 antes; teto estimado de cerca de 81 |
| C2 | ✅ | Vários autores e et al. | O primeiro autor desempata (P3) |
| C3 | ✅ | Agrupada resolvida por peça | Benchmark 100% |
| C16 | ⚠️ | Ausente da biblioteca | Cerca de 22 de 103 obras citadas não estão na biblioteca; o motivo não foi conferido caso a caso |
| C17 | ⚠️ | Ano divergente | O ano da edição e o ano de publicação são aceitos; anos ainda errados na base explicam parte das 42 não localizadas |
| C18 | ⚠️ | Metadados incompletos | Os metadados dos 189 PDFs foram recalculados; os autores que o extrator não reconhece continuam vazios |
| C20 | ✅ | Duas versões do mesmo artigo | Viram um só artigo (P3) |
| E1–E7, R1–R7, demais S e C | não medido | — | Dependem de LLM ou de um conjunto ouro |

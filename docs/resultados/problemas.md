# Problemas encontrados

| Id | Linha da matriz | Impacto | Causa (arquivo e função) | Correção |
|---|---|---|---|---|
| P1 | C18, C17 | Citações "não localizada" porque 178 de 188 artigos não tinham autores e vários tinham o ano errado | `pdf.article_metadata`: os bylines dos layouts de editoras comuns, os mastheads e o ano da edição não eram reconhecidos | Regras genéricas de byline, masthead e afiliação, em pt e en, sem nomes de autores, periódicos ou arquivos; `reindex --refresh-metadata` preserva o que a pessoa editou |
| P2 | S1, C3 | Uma lista de 134 referências era lida como 1 só entrada | `citations.numbered_entries`: um número solto bastava para tratar a lista como numerada | A lista só é numerada se a numeração começa perto de 1 e cresce em ao menos 80% das entradas |
| P3 | C2, C20 | "et al." ou cópias duplicadas da mesma obra viravam ambíguas, e uma referência fundida podia ligar o DOI de outro autor | `citations.resolve_sources`, `entry_documents` | O primeiro autor desempata; a mesma obra vira um só artigo; o sobrenome tem de bater antes de um vínculo por DOI ou título |
| P4 | R5, R7 | Apêndices e material após "Referências" não entravam no índice (6 artigos com menos de 50% indexado) | `retrieval.chunks` parava na lista de referências | Só a lista é pulada, e o texto seguinte é indexado |
| P5 | — | `--refresh-layout` sobrescreveria metadados sem `--refresh-metadata` | `reindex.refresh_layout`: variável sombreando o parâmetro | Renomeada; teste de regressão |
| P6 | S10 | 2 artigos com extração falhando e 0 trechos indexados | `pdf.layout_features`: o detector de tabelas devolvia None e o aviso do PyMuPDF corrompia o JSON no stdout | Guarda para None e avisos enviados ao stderr |
| P7 | — | O índice guardado tinha cerca de metade dos trechos que o chunker atual gera | Índice criado por uma versão antiga | `reindex --rechunk` aplicado |

Nota de desempenho: `resolve_sources`, chamado com a bibliografia em texto, reconstrói o catálogo a cada chamada (cerca de 48 s para 207 marcadores). Só o caminho de benchmark é afetado; o worker monta o catálogo uma vez.

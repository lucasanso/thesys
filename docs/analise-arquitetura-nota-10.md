# Análise da arquitetura, testes, benchmarks e plano para a nota 10

Versão 1.0 · 17/12/2026 · Referência de código: `develop` em `4dbb311`, mais as alterações locais ainda não commitadas (layout de PDF na GPU). Complementa [requisitos-nota-10.md](requisitos-nota-10.md), [melhorias-arquitetura.md](melhorias-arquitetura.md) e [requisitos-gpu-qualidade-custos.md](requisitos-gpu-qualidade-custos.md).

Todos os números deste documento foram medidos nesta análise ou recalculados a partir de arquivos já existentes (`eval/bench/out-r*.json`, tabela `usage` do banco). Nada depende de anotação humana. Os comandos para reproduzir estão na seção 8.

## 1. Resumo

1. **O Thesys não inventa fontes e é robusto na operação.** Houve 0 fontes inventadas nas quatro rodadas. A retomada sem custo, o orçamento com reservas, a limitação adaptativa de taxa e a verificação literal das citações estão sólidas. A distância entre a nota 7 e a nota 10 não está na infraestrutura.
2. **A maior parte dos erros acontece antes do julgamento.** Dos 32 erros da rodada `r4`, 22 (69%) vêm da atribuição sem citação, da resolução da citação ou do artigo errado. Só 10 vêm do julgamento do LLM. A observação O-18 da rodada `r1` («recuperação boa, julgamento fraco») deixou de valer.
3. **A Análise profunda, que é o fluxo medido, não usa o NLI nem a checagem numérica.** Os dois recursos existem só no fluxo de auditoria (`judgment.audit_claim`). As contradições que viram «indeterminada» são o maior bloco de erros do julgamento.
4. **O benchmark interno não tem validação independente.** O corte por índice par e ímpar põe os 40 artigos e as mesmas paráfrases nos dois lados. Os 74,3% de «validação» da `r4` não medem generalização. O intervalo de 95% do acerto geral vai de 68% a 86%.
5. **O custo está 27 vezes acima da meta.** O julgamento com `sabia-4-thinking` custa cerca de US$ 0,068 por afirmação. Uma tese com 200 afirmações sairia por cerca de US$ 13,70, e a meta RNF-02 é US$ 0,50.
6. **Atualização de 17/12, medida na biblioteca da Tese (seção 4.2.2).** Num conjunto de 997 casos gerado dos 188 artigos, com as citações escritas como a pesquisadora as escreve, o acerto passou de **57,7% para 74,9%** (203 corrigidos e 21 quebrados, p < 0,0001). O ganho vem da resolução de citações: o formato ABNT com «;», o rótulo do nome do arquivo e o DOI como mesma obra, que juntos levam a localização de 55,5% para 96,5%. Também ajuda a regra numérica nas contradições. Melhorar a recuperação (fusão e embeddings) não mudou o acerto final. O maior erro que resta é o julgamento das contradições.
7. **Atualização da tarde de 17/12 (seção 4.2.3).** Três mudanças levaram o acerto no mesmo conjunto para **82,7%**, contando cópias da mesma obra como um artigo (antes 77,7%; 79 corrigidos e 29 quebrados, p < 0,0001): o juiz passou a tratar um número divergente como contradição, a checagem numérica passou a ler estatísticas sem unidade e as fontes secundárias saíram da atribuição. As contradições subiram de 44% para 65,5%. O decisor v2 baixa o ECE de 0,245 para 0,035 e acerta 98% nos 69% de casos com confiança ≥ 0,90.
8. **Os requisitos da nota 10 estão certos na direção e subdimensionados no tamanho.** Para que o limite inferior do intervalo atinja as metas, são precisos cerca de 1.000 casos «sustentada» previstos e 2.400 citações, e não 1.000 casos no total. Também falta uma trilha de treino, que é o que permite usar artigos e teses da internet para melhorar o sistema, além de medi-lo.

## 2. Arquitetura atual

### 2.1 Componentes

| Componente | Tecnologia | Papel | Tamanho |
|---|---|---|---|
| `web` | React 19, Vite, Tailwind, pdf.js, Nginx | Interface, visualizador de PDF com destaque | `main.tsx` com 1.549 linhas e 74 `useState` |
| `api` | FastAPI, um arquivo | 56 rotas, autenticação por token, consentimento | `api.py` com 1.711 linhas |
| `worker` | Python, `ThreadPoolExecutor` | Ingestão, auditoria, chat em segundo plano | Um processo, filas em SQLite |
| Banco | SQLite em WAL, FTS5 | Dados, filas, checkpoints, cache de inferência, BM25 | Cerca de 77 MB hoje |
| `qdrant` | Qdrant 1.15 | Vetores bge-m3 (1.024 dimensões) | 8.956 trechos no projeto Tese |
| Modelos locais | ONNX Runtime (CPU ou MIGraphX) | bge-m3, bge-reranker-v2-m3, mDeBERTa XNLI | fp16 na GPU, int8 na CPU |
| `ocr-rocm` | Serviço isolado na rede interna | OCR de páginas digitalizadas | Opcional |
| LLM | API compatível com Chat Completions | Extração de afirmações, julgamento, tradução, chat | Maritaca (`sabia-4-thinking`, `sabiazinho-4`) |

### 2.2 Fluxo

```
Artigo PDF ─ pdf.extract (subprocesso com limite de memória) ─ OCR opcional ─ páginas e layout
          ─ retrieval.chunks (≈320 tokens, sobreposição de 55, por seção)
          ─ index_texts (título · autores · seção · vizinhos · legendas) ─ FTS5 + Qdrant
          ─ article_summaries (FTS5; usado só no perfil rápido)

Tese ─ segmentation.split_thesis (≤2.200 caracteres + bibliografia)
     ─ extraction.draft_claims (LLM marca IDs de frases; reescrita desligada no perfil WSL)
     ─ citations.citation_attribution (explícita, herdada, menção autoral)
     ─ citations.resolve_sources (catálogo da bibliografia por auditoria)
     ─ Fluxo A, auditoria: judgment.audit_claim
         consultas traduzidas · artigo inteiro quando cabe · vizinhos · desambiguação
         · 1ª, 2ª e 3ª leituras (judge) · checagem numérica · NLI
     ─ Fluxo B, Análise profunda: deep_analysis.analyze_claim
         busca restrita · compare_batch com scope_checks · percentuais pontuais
         · limites documentados · 1ª, 2ª e 3ª leituras · weigh_evidence
     ─ Sem citação (os dois fluxos): judgment.verify_uncited
         original + tradução · reranker · score_candidates (mínimo 0,65, margem 0,15) · leitura conjunta até 3 artigos
     ─ confidence.estimate_confidence (heurística) ─ risk.flag ─ results
```

### 2.3 Pontos fortes

- **Proveniência verificável.** Toda evidência precisa ser uma cópia literal de um trecho recuperado (`evidence.literal_evidence`, com alinhamento tolerante a ruído de PDF). Isso explica as 0 fontes inventadas.
- **Execução durável.** Checkpoints por afirmação (`claim_steps`), cache por identidade de entrada, reservas de orçamento, disjuntor por provedor e limitação adaptativa (AIMD). Uma reexecução sem mudanças faz 0 chamadas novas (RNF-04).
- **Privacidade.** Consentimento por projeto, remoção de e-mail e CPF, modelos locais e porta só no loopback.
- **Disciplina de testes.** 216 testes, cobertura de 80% e um teste de regressão para cada problema corrigido (P1 a P7).
- **Busca multilíngue com contexto.** O embedding inclui título, autores, seção, vizinhos e legendas (M-03 feito). A busca combina BM25 e vetores, com reranker.
- **GPU bem aproveitada.** Com fp16 e formato fixo no MIGraphX, o reranqueamento caiu de 1,8 a 4,0 s por par na CPU para 0,022 s por par na GPU (seção 4.5).

### 2.4 Problemas de arquitetura

| # | Problema | Onde | Efeito |
|---|---|---|---|
| A-01 | **Dois fluxos de verificação divergentes.** O NLI, a checagem numérica (`numbers.compare`), a tradução da consulta para fontes citadas, a leitura do artigo inteiro e a desambiguação existem só no fluxo A. `scope_checks`, percentuais pontuais e limites documentados existem só no fluxo B. | [judgment.py:630](../backend/thesys/judgment.py#L630), [deep_analysis.py:68](../backend/thesys/deep_analysis.py#L68), NLI só em [judgment.py:684](../backend/thesys/judgment.py#L684) | O fluxo medido e promovido na interface não tem a segunda leitura independente que o README descreve. Toda melhoria precisa ser feita duas vezes (M-22 pendente). |
| A-02 | **Decisão espalhada.** O veredito resulta do prompt mais cascatas de regras posteriores (`weigh_evidence`, `reconcile`, `combine`, substituições por percentual, rebaixamento por escopo). | `deep_analysis.py`, `comparison.py`, `judgment.py` | Não há um ponto único para calibrar. A confiança é heurística (`heuristica-v1`), sem relação medida com o acerto. |
| A-03 | **LLM sem determinismo.** As chamadas não fixam `temperature` nem `seed`. | [llm.py:446](../backend/thesys/llm.py#L446) | A reprodutibilidade depende só do cache. R-42 não pode ser atingida sem cache. |
| A-04 | **Reescrita das afirmações desligada no perfil em uso.** `LLM_REWRITE_CLAIMS=0` faz a consulta ser o recorte literal, sem resolver «esse efeito» ou «os autores». | [compose.wsl.yaml](../compose.wsl.yaml), [extraction.py:68](../backend/thesys/extraction.py#L68) | Pior recuperação nas afirmações que dependem do contexto (M-11 desfeito na prática). |
| A-05 | **BM25 sem radicalização** e com até 24 termos em OR; pesos fixos no RRF (1 e 1,6, k=60); limiares de atribuição sem calibração. | [db.py:138](../backend/thesys/db.py#L138), [retrieval.py:513](../backend/thesys/retrieval.py#L513), [judgment.py:410](../backend/thesys/judgment.py#L410) | 12 dos 32 erros da `r4` estão na atribuição sem citação (seção 4.2). |
| A-06 | **Índice de resumos desligado por padrão.** `shortlist` só roda no perfil rápido ou com `RAG_ARTICLE_SHORTLIST=1`, e só por FTS5. | [retrieval.py:206](../backend/thesys/retrieval.py#L206) | A busca sem citação percorre os trechos da biblioteca inteira sem um estágio por artigo (M-04 e M-15 parciais). |
| A-07 | **Avaliação fora do repositório.** Os scripts de benchmark ficam em `eval/`, ignorado pelo git, com ID de projeto e caminhos `/tmp` fixos. `quality_gate.py` existe e não roda no CI. | `eval/bench/run.py`, `.gitignore`, `.github/workflows/ci-cd.yml` | Nenhuma regressão de qualidade bloqueia um PR. |
| A-08 | **Benchmark de citações saturado.** 100% nos 94 casos sintéticos, contra 59 de 81 (73%) na tese real. | `tests/fixtures/citation_benchmark.json` | O teste não detecta as falhas que acontecem com dados reais. |
| A-09 | **Módulos grandes.** `api.py` (1.711 linhas, 56 rotas), `main.tsx` (1.549 linhas), `judgment.py` (708), `citations.py` (763). `import fcntl` em `db.py`, `api.py` e `worker.py` impede rodar os testes no Windows fora do Docker. | — | Custo de manutenção e de revisão. Não afeta a nota diretamente. |
| A-10 | **Memória do worker na ingestão.** Durante esta análise, o worker reiniciou por OOM no limite de 16 GiB às 03:27, 03:28 e 03:29 UTC enquanto ingeria o corpus externo. O subprocesso de PDF recebe `PDF_ADDRESS_SPACE` de 16 GB, o mesmo valor do limite do contêiner. | Alteração local em `pdf.py`, `worker.py` e `compose.wsl.yaml` | A ingestão do corpus de avaliação (R-01) fica presa num ciclo de reinícios. |
| A-11 | **Imagens Docker acumuladas.** Sete imagens de cerca de 40 GB (`thesys-worker-rocm*`, `thesys-ocr-rocm*`, `thesys-wsltest*`). | `docker images` | Cerca de 280 GB de disco, se as camadas não forem compartilhadas. |

## 3. Testes

Executados num contêiner descartável com a imagem `thesys-worker-rocm-wsl`, sobre uma cópia de `backend/`, sem tocar nos dados.

| Item | Resultado |
|---|---|
| Suíte completa (`pytest -q backend/tests`) | 216 testes: 213 aprovados, 2 pulados (exigem Qdrant dedicado), 1 reprovado |
| Teste reprovado | `test_synthetic_audit_throughput`: 13,4 s contra o limite de 9,5 s, só com a instrumentação de cobertura. Sem ela, passou 3 de 3 vezes (5,7 a 6,1 s). É uma asserção de tempo de relógio, sensível à máquina. |
| Tempo da suíte | 151 s com cobertura |
| Cobertura de linhas | 80% (8.050 instruções) |
| Benchmark de citações sem LLM | 100% em resolução (94 casos), vínculo (10) e segmentação (10) |

Cobertura mais baixa, em ordem:

| Módulo | Cobertura | Observação |
|---|---|---|
| `index_check.py` | 0% | Diagnóstico do índice, sem teste |
| `audit_export.py` | 35% | Exportações CSV, JSON, PDF e DOCX |
| `reindex.py` | 39% | Reindexação, usada para migrar modelos |
| `nli.py` | 52% | A segunda leitura independente |
| `benchmark.py` | 56% | O próprio medidor de qualidade |
| `run_report.py` | 56% | Relatório de diagnóstico |
| `pdf.py` | 64% | Extração e metadados (causa de P1 e P6) |
| `confidence.py` | 64% | Índice de confiança |
| `retrieval.py` | 73% | Busca, fusão e reranqueamento |

As lacunas mais relevantes para a nota são `nli.py`, `benchmark.py`, `pdf.py` e `retrieval.py`: são os módulos que as metas da nota 10 dependem de medir e mudar.

## 4. Benchmarks

### 4.1 Classificação nas rodadas internas (recalculado)

Recalculado de `eval/bench/out-r*.json` com bootstrap por documento de origem (4.000 reamostragens). «parcial» conta como acerto para os casos «sustentada», como em `run.py`.

| Rodada | Acerto | IC 95% | macro-F1 (3 classes) | Recall de contraditória | Precisão de contraditória | Indeterminadas | Artigo errado |
|---|---|---|---|---|---|---|---|
| `r1` | 64,3% | 53,2–75,3% | 0,727 | 0,500 | 0,952 | 15,0% | 9 |
| `r2` | 66,4% | 55,6–77,1% | 0,742 | 0,475 | 1,000 | 17,1% | 9 |
| `r3` | 75,7% | 66,4–84,6% | 0,814 | 0,600 | 1,000 | 10,0% | 8 |
| `r4` | 77,1% | 68,2–85,7% | 0,831 | 0,650 | 1,000 | 8,6% | 9 |

**Vazamento entre ajuste e validação.** `run.py` separa os casos por índice par e ímpar, e `gen.py` grava cada artigo em três casos seguidos, sem embaralhar. Resultado: os 40 artigos aparecem nos dois conjuntos, e as 40 paráfrases também (sem citação de um lado, com citação do outro). A diferença entre ajuste (80,0%) e validação (74,3%) é ruído, não generalização.

**Decomposição dos 32 erros da `r4`:**

| Etapa onde falhou | Erros | Detalhe |
|---|---|---|
| Atribuição sem citação | 12 (37,5%) | 7 com o artigo errado, 5 sem atribuição |
| Resolução da citação | 8 (25,0%) | Citação presente e artigo na biblioteca, mas nenhum artigo associado: 4 «fonte não disponível», 4 «indeterminada» |
| Julgamento com o artigo certo | 10 (31,3%) | 6 contradições como «indeterminada», 2 contradições como «sustentada», 1 como «fora do escopo», 1 sustentada como «indeterminada» |
| Artigo errado com citação | 2 (6,3%) | — |

O julgamento responde por menos de um terço dos erros. Corrigir só o prompt ou trocar só o modelo tem teto de cerca de +7 pontos.

**Limites do gabarito atual:** só três rótulos efetivos (sustentada, contraditória, sem atribuição); a frase de origem e a página não são gravadas, então não há Recall@k de página; o gerador não passou pelo filtro de NLI que o gerador externo usa; não há casos de «parcial», «não sustentada» nem «fora do escopo».

### 4.2 Recuperação sem LLM

Medido em 17/12 com `eval/analise/rag_bench.py` sobre uma cópia do banco, com o código do `develop` em `dcfd37a` e as configurações do `compose.wsl.yaml` (`RAG_ARTICLE_SHORTLIST=1`, `ARTICLE_SHORTLIST=12`, `RERANK_TOP=30`). Nenhuma chamada ao LLM foi feita: as traduções vieram do cache. O trecho-fonte de cada caso é a frase do artigo de onde o caso foi gerado, reencontrada pelos números (achada em 25 de 40 casos no interno e 31 de 43 no externo). Os vetores de consulta são int8 na CPU e foram comparados com a coleção fp16, o que dá uma pequena desvantagem ao canal vetorial. O reranqueador não entrou nesta medição.

**Afirmação sem citação, biblioteca inteira.** Posição do artigo certo, consulta em português (pt) e traduzida (en):

| Canal | Interno (tese, 188 artigos) @1 / @12 | Externo (PMC, 69 artigos) @1 / @12 |
|---|---|---|
| BM25 nos trechos, pt | 0,05 / 0,20 | 0,16 / 0,77 |
| BM25 nos trechos, en | **0,75 / 0,95** | **0,91 / 0,98** |
| Vetor bge-m3, pt | 0,38 / 0,88 | 0,72 / 0,98 |
| Vetor bge-m3, en | 0,50 / 0,80 | 0,79 / 0,98 |
| Lista prévia de 12 artigos (resumos + vetor), pt / en | 0,18 / 0,78 · 0,38 / 0,83 | 0,33 / 0,95 · 0,51 / 0,95 |

| O que chega ao reranqueador (união pt + en, como na produção) | Interno | Externo |
|---|---|---|
| Artigo certo entre os 30 candidatos | 35/40 (87,5%) | 43/43 |
| Artigo certo na lista prévia de alguma das consultas | 36/40 (90%) | 43/43 |
| Trecho-fonte entre os 30 candidatos | 19/25 (76%) | 29/31 |
| Trecho-fonte entre os 30 candidatos, sem a lista prévia | 22/25 (88%) | 30/31 |

**Afirmação citada, dentro do artigo citado** (`deep_analysis.evidence_rows`, consulta só em português):

| | Interno | Externo |
|---|---|---|
| Contraditória: trecho-fonte nos candidatos / nos 8 primeiros da fusão | 15/17 / 13/17 | 26/26 / 25/26 |
| Sustentada: trecho-fonte nos candidatos / nos 8 primeiros da fusão | 22/25 / 19/25 | 31/31 / 31/31 |

Leitura:

- Na biblioteca real, **o canal vetorial é o mais fraco**. O BM25 com a consulta traduzida acerta o artigo em primeiro em 75% das vezes, contra 38% a 50% do bge-m3. Mesmo assim, a fusão dá peso 1,6 ao vetor e 1 ao BM25 ([retrieval.py:551](../backend/thesys/retrieval.py#L551)).
- **A lista prévia por resumos tira o artigo certo de 10% das afirmações sem citação** antes de qualquer modelo olhar. O BM25 dos resumos é o canal mais fraco de todos (0,25 a 0,60 @12).
- **O caminho citado não usa a tradução.** Em 12% a 24% dos casos do interno, o trecho que contradiz ou sustenta a afirmação não está entre os 8 primeiros. Isso combina com a maior classe de erro de julgamento do `r4` («contraditória» lida como «indeterminada»).
- A diversificação põe no máximo 2 trechos por artigo na cabeça do reranqueador. Quando o artigo certo chega, o trecho-fonte às vezes fica de fora (76% contra 87,5%).
- **O externo não mede o problema da tese.** Os PDFs foram gerados do texto e a biblioteca é menor, e lá quase tudo passa. As duas bibliotecas de benchmark só têm negativos fora do tema (frases de geografia e história), que não testam atribuição indevida.
- **Só a recuperação já limita o acerto no interno a cerca de 88%** nas afirmações sem citação, e as citadas também perdem evidência. Para que 99% seja possível, o trecho-fonte precisa chegar ao juiz em pelo menos 99,5% dos casos.

### 4.2.1 Correções na combinação de canais (17/12)

Variantes medidas com o mesmo `rag_bench.py`, agora com o reranqueador fora e a divisão ajuste/validação por documento de origem. Os números são ajuste / validação.

| Variante | Artigo certo nos candidatos (sem citação) | Trecho-fonte nos candidatos | Trecho-fonte nos 12 primeiros |
|---|---|---|---|
| V0 atual (lista prévia por resumos, vetor 1,6) | 14/18 · 21/22 | 10/13 · 9/12 | 10/13 · 9/12 |
| V1 lista prévia pelo melhor trecho BM25 de cada artigo | 18/18 · 21/22 | 13/13 · 10/12 | 12/13 · 9/12 |
| **V4 = V1 + pesos iguais (1 e 1)** | **18/18 · 21/22** | **13/13 · 11/12** | **13/13 · 11/12** |
| V3 sem lista prévia; V5 BM25 1,6; V6 a V8 até 4 trechos por artigo, lista de 20 | sem ganho sobre V4 | | |

Na afirmação citada, passar também a consulta traduzida levou o trecho-fonte aos 8 primeiros em 15/17 contraditórias (antes 13/17) e em 24/25 sustentadas (antes 19/25).

O que mudou no código:

- `retrieval.shortlist` ordena os artigos pelo melhor trecho BM25 (`passage_ranking`), e não mais pelo resumo. O índice de resumos continua disponível com `RAG_SHORTLIST_SOURCE=resumos`. O teto de `ARTICLE_SHORTLIST` subiu para 40.
- `retrieval.fusion_weights` passou a usar pesos iguais por padrão. Os pesos podem ser ajustados com `RAG_LEXICAL_WEIGHT` e `RAG_SEMANTIC_WEIGHT`, e o limite de trechos por artigo com `RAG_PER_DOCUMENT`.
- `deep_analysis.evidence_rows` busca com a consulta original e com a traduzida (`judgment.queries`) e funde os resultados pelo maior escore do reranqueador, como a atribuição sem citação já fazia.

**Classificação de ponta a ponta, 140 casos da Tese** (`eval/bench/cases.json`, mesmo LLM e mesma configuração; base = `949a00a`):

| | Base | Correções |
|---|---|---|
| Acerto | 80,7% [72,5–88,7] | 83,6% [74,6–91,7] |
| Acerto contando cópias da mesma obra como um artigo | 82,9% | 85,7% |
| Contraditória · sem referência · sustentada · sem fonte | 70,0 · 80,0 · 82,5 · 100 | 72,5 · 85,0 · 85,0 · 100 |
| Artigo errado | 9,5% | 7,6% |

Foram 9 casos corrigidos e 5 piorados. O teste de sinais dá p = 0,42, então 140 casos não bastam para separar os dois. A medição com 848 casos está na seção 4.2.2.

**A biblioteca da Tese também produz erros.** Dos 8 casos de «artigo errado» com as correções, só 1 é erro de recuperação:

- 4 vêm de cópias da mesma obra. Há 7 grupos de duplicatas, achados por DOI igual ou por texto igual. Seis são o mesmo PDF importado duas vezes e um é o original em inglês ao lado da tradução em português. A lista fica em `eval/tese/equivalencias.json`, fora do git.
- 3 vêm de documentos que não são fonte primária, mas estão cadastrados como artigo: uma tese de doutorado inteira (193 páginas) e o rascunho do próprio texto da tese. Uma tese parafraseia dezenas de artigos e ganha a atribuição deles. Se o texto auditado também estiver na biblioteca, ele confirma a si mesmo.

**Embeddings.** Referência do bge-m3 de produção (vetores fp16 do Qdrant), nas 740 consultas geradas dos artigos da Tese, contando cópias da mesma obra como um artigo:

| Modelo | Artigo de origem @1 / @5 / @12 / @20 (309 sem citação) | Trecho-fonte no artigo @1 / @3 / @8 (431 citadas) |
|---|---|---|
| bge-m3 (produção) | 0,583 / 0,812 / 0,887 / 0,922 | 0,573 / 0,812 / 0,942 |
| Snowflake Arctic-L v2 (int8, CPU) | 0,628 / 0,838 / 0,903 / 0,929 | 0,536 / 0,800 / 0,951 |

O Arctic acha o artigo um pouco melhor e o trecho um pouco pior. As diferenças cabem na margem de cerca de ±2,7 pontos. O Qwen3-Embedding-0.6B não foi medido, porque a exportação ONNX dele pede as entradas de cache de decodificação. Como a seção 4.2.2 mostra que recuperar melhor não muda o acerto final, **trocar o modelo de embeddings não compensa uma reindexação**.

Essa medição isola o canal vetorial. Na produção, o BM25 sobre a consulta traduzida cobre a maior parte do que o vetor perde.

### 4.2.2 Conjunto gerado dos 188 artigos da Tese

`eval/tese/gen.py` (fora do git) gera até 2 frases de resultado por artigo, sempre pelo mesmo procedimento:

- **Sustentada citada:** a frase reescrita pelo `sabiazinho-4`, aceita só se mantém os números e se o NLI dá implicação ≥ 0,85.
- **Sem referência:** a mesma frase, sem a citação.
- **Contraditória citada:** a frase com um número trocado, ou com o sentido invertido pelo LLM e NLI de contradição ≥ 0,5.
- **Sem fonte e fonte não disponível:** frases de artigos do PMC sobre o mesmo tema, que não estão na biblioteca.
- **Fora do tema:** frases fora do tema da biblioteca.

O conjunto é marcado `circular`, porque o NLI do gerador é o mesmo da verificação.

**v1 (848 casos, citações montadas pelos metadados do PDF):**

| | Base `949a00a` | Correções da busca (4.2.1) |
|---|---|---|
| Acerto | 75,1% [71,5–78,9] | 74,4% [70,6–78,3] |
| Contando cópias da mesma obra como um artigo | 78,1% | 77,4% |
| Corrigidos · quebrados (pareado) | | 23 · 29 (p = 0,49) |

**As correções da busca não mudam o acerto final.** O trecho-fonte chega mais vezes ao juiz, mas o juiz não decide melhor com ele. Os 2,9 pontos do conjunto de 140 casos eram ruído.

Na base, a contraditória acerta 37% (215 casos). O erro dominante é o artigo certo julgado «parcial» (51), «indeterminada» (32), «sustentada» (22) ou «fora do escopo» (14). Nas contradições por número trocado:

| Sinal independente | Casos | Acerto |
|---|---|---|
| Conflito numérico e NLI de contradição ≥ 0,5 | 37 | 70% |
| Conflito numérico, NLI < 0,5 | 10 | 50% |
| A checagem nem rodou (citação não ligada, ambígua ou sem evidência) | 47 | 0% |
| Sem conflito detectado | 96 | 20 a 31% |

Uma parte das contradições do v1 é defeito do gerador. O número trocado às vezes era acessório (chamada de nota colada à palavra, número de tabela, «décadas de 70», denominador de taxa), e aí a frase não contradiz a fonte. O v2 deixa esses números de fora.

**Regra numérica** (`verification.apply_checks`). Se o valor diverge da fonte e o NLI também lê contradição (≥ 0,5), «sustentada», «parcial» ou «fora do escopo» passam a «contraditória». Antes, a divergência só rebaixava «sustentada» a «parcial». Simulada sobre as respostas gravadas (`eval/tese/simulate.py`):

| Rodada | Contraditórias corrigidas | Sustentadas quebradas |
|---|---|---|
| Base | 10 | 0 de 216 |
| Correções da busca | 7 | 0 |

A regra só com NLI (≥ 0,9, sem conflito numérico) corrigiria 32, mas quebraria 8 sustentadas, e ficou de fora. O alarme falso da regra numérica é medido em paráfrases que conservam os números por construção. Em teses reais, arredondamentos e subgrupos podem gerar conflitos falsos, e isso precisa ser medido no corpus R-01.

**Citações.** Os metadados dos PDFs da Tese estão ruins: 43 dos 188 artigos não têm autores, 22 não têm ano, e nenhum passou pelo registro aberto. Às vezes os autores extraídos são só os últimos do artigo. Mas 170 dos 188 arquivos trazem no nome a citação que a pesquisadora usa, como «(Silva et al., 2018) Título do artigo.pdf», e em 62 deles ela difere dos metadados. O v2 cita os artigos por esse rótulo. Resolução de citações sozinha, sem LLM, nos 578 casos citados do v2 (`eval/tese/citations_check.py`):

| | Base | Correções |
|---|---|---|
| Ligada ao artigo certo | 321 (55,5%) | 558 (96,5%) |
| Não localizada | 197 | 2 |
| Ambígua | 14 | 12 (três pares de obras com o mesmo autor e ano, que sem a bibliografia da tese não dá para separar) |
| Outro artigo | 46 | 6 |

O que mudou em `citations.py`:

- **`matches_author`** passou a separar os autores da citação por «;». Antes, uma citação ABNT de dois autores, como «(SILVA; COSTA, 2020)», nunca casava, nem com metadados corretos. Com «&» ela casava.
- **`file_label` e `labeled`** leem o rótulo autor-data do nome do arquivo. `author_lists` e `article_years` passam a considerar esse rótulo junto dos metadados do PDF e do registro aberto.
- **`same_work`** trata como uma só obra os arquivos com o mesmo DOI, como a tradução ao lado do original, e não só os de mesmo título e ano.

**v2 (997 casos, citações pelo rótulo do arquivo, sem trocar números acessórios), de ponta a ponta:**

| | Base `949a00a` | Todas as correções (busca, citações, regra numérica) |
|---|---|---|
| **Acerto** | 57,7% [53,4–62,1] | **74,9% [71,4–78,4]** |
| Contando cópias da mesma obra como um artigo | 59,5% | 77,7% |
| Ajuste · validação | 59,5% · 59,4% | 78,3% · 76,6% |
| Sustentada · contraditória | 51,5% · 19,2% | 90,0% · 44,3% |
| Sem referência · sem fonte · fonte não disponível | 93,9 · 89,1 · 88,6 | 93,9 · 85,9 · 88,6 |
| Artigo errado | 13,5% | 6,8% |
| Corrigidos · quebrados (pareado) | | **203 · 21 (p < 0,0001)** |

Na base, 211 das 578 afirmações citadas não eram ligadas a nenhum artigo, e todas erravam. As ligadas acertavam 79,3% (sustentadas) e 29,5% (contraditórias). As 203 correções são quase todas citações que agora são localizadas: 90 sustentadas e 53 contraditórias que antes davam «fonte não disponível». Ajuste e validação sobem por igual.

O erro que resta é o julgamento das contradições com o artigo certo, que o juiz lê como «parcial» (62), «indeterminada» (32), «sustentada» (31) ou «fora do escopo» (25). É o item 4 da seção 6.5.1.

### 4.2.3 Contradições, calibração e fontes secundárias (17/12, tarde)

O que mudou:

- **Juiz (`comparison.py`, revisões `evidence-scope-9` e `original-excerpt-4`).** O prompt pede a comparação de cada número com a fonte. Um único valor divergente na mesma medida, população e condições passa a ser «contraditória», e não «parcial». «Parcial» fica para a fonte que confirma uma parte e não trata do resto.
- **Checagem numérica (`numbers.py`).** Um número sem unidade herda a estatística escrita antes dele: OR, HR, RR, IC, p, n, percentil, «hazard ratio», «intervalo de confiança [IC] de 95%», «p menor que», «nível de significância». Ela também lê ordinais («20th percentile») e grupos («idosos», «inpatients»). Quando a citação e a afirmação compartilham outro número, um valor que sobra de cada lado, do mesmo tipo, é divergência. Contra a frase de origem, a detecção das contradições numéricas foi de 84 para 155 em 248 (de 34% para 63%). As afirmações corretas tiveram os mesmos 2 conflitos falsos de antes, em 291 e em 311.
- **Busca funda antes de «indeterminada» (`deep_analysis.py`).** Quando as leituras não citam nada da fonte citada, o reranker ordena 60 candidatos dela, e o juiz lê uma última vez os trechos ainda não lidos.
- **Fontes secundárias (`sources.py`).** Uma tese, dissertação ou rascunho na biblioteca sai da atribuição sem citação. O critério é o nome do arquivo ou mais de 0,8 citações ABNT por mil palavras em português. Na Tese, ele marca exatamente os 2 documentos secundários, e o artigo mais denso fica em 0,37.
- **Metadados abertos.** Com o aval da pesquisadora, `open_metadata refresh` completou a Tese: 142 de 188 artigos com registro do OpenAlex, autores de 145 para 169, ano de 166 para 176 e DOI de 100 para 143.
- **Primeiro autor (`citations.cites_author`).** O registro aberto traz a lista completa de coautores. Com ela, citações de obras que não estão na biblioteca passaram a casar com outro artigo do mesmo ano em que o sobrenome era coautor: 8 de 44 casos. Agora o nome citado precisa ser o primeiro autor em uma das listas. Medido sem LLM, as obras ausentes certas foram de 36 para 43 de 44, sem perder nenhuma citação localizada.
- **Decisor v2 (`decisor.py`).** Ele calibra todos os veredictos conclusivos, inclusive os sem citação. Os sinais novos são o estado da citação e a pontuação, a margem e o número de candidatos da atribuição. A confiança calibrada vale em todas as saídas de `analyze_claim`.

**v2, de ponta a ponta (`tesev2-r2`, contando cópias da mesma obra como um artigo):**

| | Manhã (`676929b`) | Tarde |
|---|---|---|
| **Acerto** | 77,7% [74,7–80,7] | **82,7% [79,8–85,5]** |
| Sem juntar cópias | 74,9% | 79,4% [75,7–83,2] |
| Ajuste · validação | 78,3% · 76,6% | 82,6% · 83,1% |
| Com citação (622) | 68,8% | **76,2%** |
| Sustentada · contraditória · fonte não disponível | 90,0 · 44,3 · 88,6 | 86,3 · **65,5** · 79,5 |
| Sem citação (375) | 92,5% | 93,6% |
| Sem referência · sem fonte (mesmo tema) | 93,9 · 79,5 | 94,2 · 86,4 |
| Macro-F1 · precisão sustentada · precisão contraditória | 0,797 · 0,912 · 0,984 | 0,825 · 0,946 · 0,969 |
| Indeterminadas | 7,0% | 7,8% |
| Atribuições à tese ou ao rascunho da biblioteca | 8 | 0 |
| Corrigidos · quebrados (pareado) | | **79 · 29 (p < 0,0001)** |

As contradições viraram acerto quando o juiz deixou de chamar o número trocado de «parcial» (37 casos), de «sustentada» (13) e de «fora do escopo» (10). A queda em «fonte não disponível» é a ligação por coautor descrita acima, e a rodada foi feita antes da correção. A busca funda não reduziu as indeterminadas: 5 sustentadas e 5 contraditórias passaram a «indeterminada».

**O que ainda erra nas contradições.** Das 99 contradições erradas com o artigo certo, 94 são números trocados. Os sentidos invertidos acertam 95%, e os números trocados, 61%.

- Em 16 das 30 que terminam «indeterminada», nenhum trecho do artigo citado chega ao juiz.
- Nas «parciais», o juiz escreve a divergência na justificativa («especifica 60 anos, e não 30») e mesmo assim não conclui contradição.

Depois da rodada, `verification.apply_checks` passou a tratar como contradição uma leitura «parcial» ou «fora do escopo» com valor divergente, mesmo sem o NLI. Recalculado sobre as evidências gravadas da r2, isso corrige 7 casos e não muda nenhuma sustentada.

**Calibração (decisor v2, treinado na metade de ajuste e medido na de validação):**

| | Heurística | Decisor v2 |
|---|---|---|
| ECE (meta ≤ 0,05) | 0,245 | **0,035** (0,045 com o benchmark externo no treino) |
| Confiança ≥ 0,90 | | 68,7% dos casos, **98,0% de acerto** |
| Confiança ≥ 0,80 | | 80,3% dos casos, 97,9% de acerto |

Antes, um caso com confiança 0,99 acertava 45%. Com a confiança calibrada, o sistema pode concluir sozinho cerca de 70% das afirmações com 98% de acerto e levar o resto à revisão.

**Piso da atribuição sem citação (T-06).** Subir `RAG_RERANK_FLOOR` até 7 leva o acerto sem citação a 98–100%, mas a fonte achada cai de 80% para 18%. A métrica conta como certo apontar que falta citação, por isso o piso não é uma alavanca real. Ele fica em 0.

**Custo sem cache:** US$ 47,86 em 1.487 chamadas, ou US$ 0,048 por afirmação. São cerca de US$ 9,60 por tese de 200 afirmações, 19 vezes a meta RNF-02.

**R-50 e R-51, protótipos medidos (`coherence.py`, `terminology.py`).** Nenhum dos dois está no fluxo da auditoria.

| | Detecção (meta) | Alarme no texto intacto (meta) |
|---|---|---|
| R-50, só a regra (257 documentos, 108 números alterados) | 67,6% (≥ 90%) | 10,9% dos documentos (≤ 2%) |
| R-50, regra frouxa + confirmação do modelo barato com os valores ocultos | 56,5% | 5,8% |
| R-51, siglas (as 2 teses da biblioteca) | 4 de 4 definições removidas | 6 de 160 e 0 de 64 siglas |

Na R-50, o modelo barato rejeita um terço das repetições verdadeiras. Sem ocultar os valores, ele tomava a própria divergência como sinal de «outro resultado» (204 de 391 respostas). Faltam teses com capítulos para um teste justo.

### 4.3 Resolução de citações

| Conjunto | Resultado |
|---|---|
| Fixture sintética (`citation_benchmark.json`) | 100% em 94 casos, sem nenhuma falha |
| Tese real, 103 marcadores autor-data ([baseline.md](resultados/baseline.md)) | 59 localizadas de um teto de cerca de 81 (73%), 1 com artigo errado |
| `r4`, casos com citação gerada a partir dos metadados | 8 de 80 sem artigo associado (10%) |

A fixture não representa mais as falhas reais. Ela deve ganhar os casos que falharam na tese e no corpus externo, cada um com o motivo (R-61).

### 4.4 Custo

Da tabela `usage` (chamadas com uso registrado):

| Etapa | Modelo | Chamadas | Custo | Custo por chamada | Latência média |
|---|---|---|---|---|---|
| Julgamento da Análise profunda (`r1`, 140 casos) | `sabia-4-thinking` | 192 | US$ 9,56 | US$ 0,050 | 13,9 s |
| Chat fundamentado | `sabiazinho-4` | 215 | US$ 0,24 | US$ 0,0011 | 1,6 s |
| Julgamento (testes antigos) | `gpt-5-nano` | 168 | US$ 0,16 | US$ 0,0009 | 7,3 s |

- `r1`: 1,37 chamadas por afirmação e **US$ 0,068 por afirmação**. Uma tese com 200 afirmações custaria cerca de US$ 13,70, **27 vezes** a meta RNF-02 (US$ 0,50).
- Cada chamada do `sabia-4-thinking` gasta cerca de 2.000 tokens de entrada e 1.000 de saída. A saída é cara e quase toda de raciocínio: o esforço `low` só é pedido na extração ([llm.py:389](../backend/thesys/llm.py#L389)), não no julgamento.
- Foram 247 chamadas com falha (média de 74 ms, típico de limitação de taxa) e 21 respostas inválidas que custaram US$ 1,08.

### 4.5 Latência

Tempo por afirmação nas auditorias gravadas no banco (`timings` de cada resultado):

| Auditoria | Perfil | Afirmações | Média | p50 | p95 | Reranqueamento por par | Parte do reranqueamento no tempo |
|---|---|---|---|---|---|---|---|
| `ed3ddbef` (16/12) | CPU int8 | 25 | 68,0 s | 71,9 s | 111,4 s | 4,05 s | 85% |
| `0a7755a8` (16/12) | CPU int8 | 39 | 42,3 s | 47,2 s | 54,0 s | 1,78 s | 92% |
| `41defe50` (16/12) | CPU int8 | 39 | 87,0 s | 82,6 s | 184,5 s | — | 91% |
| `3c014298` (17/12) | GPU fp16 | 9 | 8,2 s | 1,1 s | 17,7 s | 0,022 s | 3% |

No perfil de CPU, que é o padrão do `compose.yaml`, o reranqueador responde por 85% a 92% do tempo de cada afirmação. O tempo medido inclui a espera na fila única do modelo, disputada por até 16 afirmações simultâneas. Na GPU o problema desaparece, e o tempo passa a ser o do LLM (cerca de 14 s por chamada no `sabia-4-thinking`, menos quando há cache).

O teste do NLI na Análise profunda, previsto aqui, não foi rodado. O commit `7cca6f6` passou a usar o NLI e a checagem numérica nesse fluxo (`thesys.verification`), então o efeito deve ser medido pelo benchmark de casos.

## 5. Propostas de otimização

Ordenadas por ganho esperado na nota. O ganho é uma estimativa, a ser confirmada pelo benchmark da seção 6.

| # | Mudança | Resolve | Ganho esperado | Como medir |
|---|---|---|---|---|
| O-01 | **Fluxo único de verificação** (`verify_claim`), com o melhor dos dois: NLI, checagem numérica, consultas traduzidas, artigo inteiro, desambiguação, `scope_checks` e percentuais. | A-01 | Parte dos 10 erros de julgamento, sobretudo as 6 contradições indeterminadas | Recall de contraditória na mesma rodada |
| O-02 | **Decisor calibrado.** Trocar as cascatas de regras por um agregador treinado (regressão logística ou boosting) sobre sinais: veredito e concordância das leituras, NLI, checagem numérica, escopo, pontuação do reranker, margem entre artigos. Treinado no conjunto de ajuste (seção 6.3). | A-02 | ECE ≤ 0,05 e menos indeterminadas sem perder precisão | ECE, curva de confiabilidade, taxa de indeterminadas |
| O-03 | **Atribuição sem citação em dois estágios.** Escolher artigos por um índice vetorial de resumos e pela busca agregada por artigo, e só depois os trechos. Limiares de `score_candidates` calibrados pela varredura da seção 4.2. | A-05, A-06 | Parte dos 12 erros de atribuição | Hit@1, Hit@3 e falsos positivos nos casos sem fonte |
| O-04 | **Resolução com metadados abertos.** Completar autores, ano e título por uma cópia local de OpenAlex ou Crossref; comparação tolerante de sobrenomes (partículas, compostos, «Filho»). | R-10, R-20 | Até os 8 erros de resolução | Citações localizadas no corpus JATS |
| O-05 | **Reescrita barata das afirmações.** Religar `LLM_REWRITE_CLAIMS` com o modelo barato (`sabiazinho-4`) só nas afirmações com retomada («esse», «os autores», «tal efeito»). | A-04 | Recuperação das afirmações dependentes de contexto | Hit@3 nos casos com anáfora |
| O-06 | **Cascata de custo.** O NLI e um verificador local resolvem os casos claros. O modelo barato faz a primeira leitura. O `sabia-4-thinking` entra só em divergência, alerta crítico ou baixa margem. Pedir `reasoning_effort=low` também no julgamento. | Custo | De US$ 0,068 para menos de US$ 0,01 por afirmação, se 90% dos casos forem resolvidos antes do modelo caro | Custo e macro-F1 na mesma rodada |
| O-07 | **Determinismo.** `temperature=0` e `seed` quando o provedor aceitar, com o identificador da revisão do modelo no relatório. | A-03 | R-42 mensurável | Três execuções sem cache |
| O-08 | **BM25 melhor.** Consulta com os 12 a 15 termos de maior IDF e radicalização (Snowball pt e en) aplicada antes de indexar, ou os vetores esparsos do bge-m3 no lugar do FTS5. | A-05 | Ganho no BM25 isolado (seção 4.2) | Hit@k do BM25 e do híbrido |
| O-09 | **Reranqueamento na CPU.** Reduzir `RERANK_TOP` de 30 para 12 no perfil de CPU, reaproveitar as pontuações entre a busca inicial e a ampliada, e avaliar um reranker menor. | Latência | De 42–87 s para menos de 20 s por afirmação | p95 por afirmação no perfil `compose.yaml` |
| O-10 | **Memória do worker.** Rodar o layout de PDF num serviço separado, como o OCR, ou limitar o subprocesso a uma fração do limite do contêiner e a um PDF por vez. | A-10 | Fim dos reinícios por OOM | `docker events --filter event=oom` |
| O-11 | **Avaliação versionada e no CI.** Levar geradores e executores para um diretório versionado, sem IDs fixos; rodar `citation_benchmark`, a recuperação sem LLM e `quality_gate` em todo PR com um corpus pequeno de acesso aberto. | A-07, A-08 | Regressões bloqueadas | PR com piora reprovado |
| O-12 | **Teste de vazão robusto.** Trocar o limite absoluto de 9,5 s por uma razão contra uma medida de referência na mesma execução, ou marcar como teste de desempenho separado. | Teste instável | Sem falsos alarmes | CI estável com e sem cobertura |
| O-13 | **Divisão de `api.py` e `main.tsx`** em módulos por recurso (projetos, documentos, auditorias, chat). | A-09 | Manutenção | — |

## 6. Plano para a nota 10

Restrição: nenhuma anotação humana nem validação científica. Os dados vêm de artigos e teses de acesso aberto da internet, e o gabarito vem da estrutura dos documentos, de transformações com rótulo conhecido e de conjuntos públicos já rotulados.

### 6.1 Correções em [requisitos-nota-10.md](requisitos-nota-10.md)

| Item | Como está | Proposta |
|---|---|---|
| Tamanho da amostra (R-01, R-03) | 1.000 casos, 80 por classe, 1.500 citações | Dimensionar pela meta mais exigente com o limite inferior do intervalo de Wilson e efeito de grupo 2: **≥ 1.000 «sustentada» previstos**, **≥ 1.000 casos para indeterminadas**, **≥ 2.400 citações** para o vínculo errado ≤ 0,5%, **≥ 1.500 casos repetidos** para a reprodutibilidade e ≥ 150 documentos citantes. Ver a tabela abaixo. |
| Linha de base | 77,1% como «atual» | Registrar 77,1% com IC 68,2–85,7% e informar que a validação da `r4` tem vazamento. A primeira rodada no corpus externo passa a ser a linha de base. |
| Treino | Ausente | Acrescentar a trilha T-01 a T-06 (seção 6.3). Medir não basta: os artigos da internet também servem para ajustar os modelos locais. |
| Contaminação | Ausente | O LLM pode ter lido os artigos de acesso aberto no pré-treino. O conjunto de validação deve usar só documentos publicados depois da data de corte do modelo julgador, e o relatório registra essa data. |
| Circularidade | R-03 usa dois modelos para conferir paráfrases | O modelo que gera ou confere os casos tem de ser de família diferente do que julga. As transformações com regra determinística (número, negação, população) têm prioridade sobre as geradas por LLM. |
| Âncora externa | Ausente | Medir também num conjunto público rotulado por especialistas, como o SciFact, que já tem um projeto no banco sem vetores fp16 (O-17). Se o acerto no SciFact ficar muito abaixo do acerto nos casos construídos, os casos construídos estão fáceis demais. |
| Fluxo único | Ausente como pré-requisito | M-22 (O-01) antes de R-30 e R-40. Sem isso, cada ajuste vale só para um dos fluxos. |

Tamanho de amostra necessário para que o limite inferior do intervalo de 95% atinja a meta:

| Meta | Valor real suposto | n sem efeito de grupo | n com efeito de grupo 2 |
|---|---|---|---|
| Acerto ≥ 92% | 95% | 315 | 629 |
| Acerto ≥ 92% | 94% | 707 | 1.414 |
| Precisão de «sustentada» ≥ 0,97 | 0,985 | 497 | 994 |
| Precisão de «contraditória» ≥ 0,95 | 0,98 | 203 | 406 |
| Indeterminadas ≤ 3% | 1,5% | 497 | 994 |
| Citações localizadas ≥ 97% | 98,5% | 497 | 994 |
| Vínculo errado ≤ 0,5% | 0,1% | 1.195 | 2.389 |
| Recall@20 ≥ 95% | 97,5% | 292 | 584 |
| Reprodutibilidade ≥ 98% | 99% | 753 | 1.506 |

Com os 140 casos atuais, o intervalo de Wilson do acerto da `r4` vai de 69,5% a 83,3%. Nenhuma meta da nota 10 é verificável nesse tamanho.

### 6.2 Corpus e gabarito sem anotação humana

| Fonte | O que fornece | Gabarito que sai dela | Requisitos |
|---|---|---|---|
| PubMed Central, subconjunto de acesso aberto (JATS XML) | Artigos em inglês com `<xref ref-type="bibr">` ligando cada citação à referência | Citação → obra citada; metadados; ordem de leitura; frase citante | R-01, R-10, R-11, R-20, R-21 |
| SciELO (JATS XML) | Artigos em português e espanhol com a mesma marcação | O mesmo, em português | R-01, R-20 |
| BDTD e repositórios institucionais | Teses e dissertações em PDF, ABNT | Referências pela lista, citações por regra, seções pelo sumário | R-01, R-20, R-50 |
| arXiv (fonte LaTeX) | `\cite{}` ligado ao `.bib` | Citação → obra; PDF gerado por LaTeX | R-11, R-20 |
| OpenAlex e Crossref | Metadados abertos | Autores, ano, título e DOI de referência | R-10 |
| SciFact e conjuntos semelhantes (HealthVer, COVID-Fact) | Afirmações com rótulo SUPPORTS ou REFUTES e frases de justificativa, feitas por terceiros | Âncora de realismo para o veredito | 6.1 |

O projeto «Benchmark externo (PMC, acesso aberto)» já está sendo montado: 15 artigos prontos, 3 na fila, 1 em processamento e 1 com falha no momento desta análise, e `eval/external/cases.json` tem 157 casos. Os casos do gerador externo passam pelo filtro de NLI e já estão embaralhados, mas ainda são poucos e usam um único tema (envelhecimento e músculo). R-01 pede 5 áreas.

Em paralelo a esta análise, `eval/corpus/` começou a implementar R-01 a R-04 (`build.py` com hashes, `split.py` por documento, periódico, primeiro autor e área, `cases.py` com as transformações de R-03). Dois pontos a conferir nesse trabalho:

- `cases.py` usa por padrão `LLM_MODEL` para gerar e `sabiazinho-4` para conferir. Os dois são da mesma família do julgador (`sabia-4-thinking`). Para evitar a circularidade, gere ou confira com um modelo de outra família.
- A seleção não filtra pela data de corte do modelo julgador. Os artigos de 2026 já selecionados ajudam, mas a regra deve ser explícita no `split.py`.

**Regras do gabarito:**

- Separar ajuste e validação por documento citante, periódico, primeiro autor e área. Uma área inteira só na validação.
- Gravar em cada caso a frase de origem, a página e a transformação aplicada, para medir Recall@k de página e analisar o erro por tipo.
- Remover duplicatas por DOI, título normalizado e semelhança de texto (MinHash) antes de dividir.
- Validação só com documentos posteriores à data de corte do modelo julgador.

### 6.3 Trilha de treino com dados da internet

O que hoje é ajuste manual de prompts e limiares passa a ser treino reprodutível, sempre no conjunto de ajuste e nunca no de validação.

| # | O que treinar | Dados | Rótulo | Resolve |
|---|---|---|---|---|
| T-01 | Reranker (bge-reranker-v2-m3) ajustado | Pares (frase citante, trechos da obra citada) do PMC e SciELO | O trecho que o NLI e o BM25 apontam como mais próximo da frase citante é positivo; trechos da mesma obra e de obras vizinhas são negativos difíceis | R-30, atribuição sem citação |
| T-02 | Verificador local (mDeBERTa ou similar) ajustado | Pares (trecho, afirmação) das transformações de R-03, em português e inglês, mais SciFact traduzido com retrotradução conferida | Rótulo da transformação | O-01, O-06, segunda leitura independente |
| T-03 | Destilação do julgamento | 10 a 20 mil pares julgados pelo `sabia-4-thinking`, aceitos só quando o veredito do professor coincide com o rótulo da transformação | Veredito do professor filtrado | Custo (RNF-02): o aluno local resolve a maior parte dos casos |
| T-04 | Decisor calibrado (O-02) | Sinais de cada etapa nos casos de ajuste | Rótulo da transformação | R-40, R-41 |
| T-05 | Extração de metadados e referências | PDFs com JATS correspondente | Campos do JATS | R-10, R-11 |
| T-06 | Limiares e pesos (RRF, `RAG_RERANK_MIN`, margem, `RERANK_TOP`) | Varredura no conjunto de ajuste | Hit@k e falsos positivos | R-30 |

Controle de qualidade do treino: cada modelo treinado é comparado com o original na validação, com o mesmo comando, e só substitui o original se melhorar o limite inferior do intervalo. Os pesos ficam no volume de modelos com o hash do conjunto de treino.

### 6.4 Arquitetura-alvo

```
Tese ─ segmentação por parágrafo, com seção e parágrafo anterior (M-08)
     ─ extração de afirmações + reescrita barata só quando há retomada (O-05)
     ─ atribuição: explícita · herdada · menção autoral · inferida
     ─ resolução por tabela da bibliografia ligada ao corpus, com OpenAlex/Crossref local (M-07, O-04)
     ─ recuperação
         estágio 1: artigos (resumos vetoriais + agregação por artigo)          (O-03)
         estágio 2: trechos (híbrido com pesos ajustados + reranker ajustado)   (T-01, T-06)
     ─ verificação em cascata, num fluxo único (O-01)
         1. regras determinísticas: números, unidades, direção do efeito
         2. verificador local ajustado + NLI                                    (T-02)
         3. LLM barato na primeira leitura
         4. LLM forte só em divergência, alerta crítico ou baixa margem          (O-06, T-03)
     ─ decisor calibrado sobre os sinais de todas as etapas                      (O-02, T-04)
     ─ resultado: veredito, confiança calibrada, evidência literal e traço da busca (M-29)
```

Os pontos fortes atuais continuam: evidência literal obrigatória, checkpoints, cache por identidade, orçamento com reserva e consentimento por projeto.

### 6.5 Mudanças no sistema, por ordem de ganho

1. **Fase 0 — medir certo (alguns dias).** Corrigir o vazamento do benchmark; gravar frase de origem e página; mover a avaliação para um diretório versionado; ligar `quality_gate`, o benchmark de citações e a recuperação sem LLM ao CI (O-11); fixar `temperature` e `seed` (O-07); tornar o teste de vazão robusto (O-12); resolver os reinícios do worker (O-10).
2. **Fase 1 — corpus (R-01 a R-04)** com os tamanhos da seção 6.1, a âncora SciFact e a validação posterior à data de corte.
3. **Fase 2 — fluxo único (O-01).** Pré-requisito das fases seguintes.
4. **Fase 3 — antes do julgamento, 69% dos erros.** Resolução com metadados abertos (O-04, R-10, R-20); atribuição em dois estágios com limiares calibrados (O-03, T-06); reescrita barata (O-05); reranker ajustado (T-01); BM25 melhor (O-08).
5. **Fase 4 — julgamento, 31% dos erros.** Verificador local (T-02); NLI e checagem numérica no fluxo único; decisor calibrado (O-02, T-04); nova busca antes de declarar «indeterminada» (R-40).
6. **Fase 5 — custo e latência.** Cascata (O-06, T-03); reranqueamento na CPU (O-09). Meta: RNF-01 a RNF-03 no mesmo comando de liberação.
7. **Fase 6 — escopo do orientador.** Coerência interna (R-50) e aderência ao referencial (R-51), com contradições e definições removidas por construção.

### 6.5.1 Próximos passos depois da medição na Tese (17/12)

As medições das seções 4.2.1 e 4.2.2 mudam a ordem acima. **A recuperação deixou de ser o gargalo.** O que derruba o acerto na biblioteca real é a ligação entre citação e artigo, e depois o julgamento das contradições.

1. **Feito: resolução de citações.** ABNT com «;», rótulo do nome do arquivo, DOI como mesma obra. A localização das citações passou de 55,5% para 96,5%, medida sem LLM.
2. **Feito: regra numérica.** Corrige de 7 a 10 contraditórias em 848 casos, sem quebrar nenhuma sustentada. O alarme falso precisa ser medido em teses reais (R-01).
3. **Higiene da biblioteca, no produto:**
   - avisar, na importação, sobre duplicatas por DOI ou por texto igual (7 grupos na Tese);
   - marcar teses, dissertações e o próprio texto auditado como fontes secundárias, e preferir a fonte primária na atribuição (8 a 9 casos em 848);
   - rodar `python -m thesys.open_metadata refresh` na Tese. Isso envia DOIs e títulos ao OpenAlex e ao Crossref e precisa do aval da pesquisadora.
4. **Julgamento das contradições, o maior erro que resta.** Mesmo com o artigo certo, só 29,5% das contraditórias acertam no v2 da base. O juiz lê um número trocado como «parcial», e a checagem numérica não pega limites de IC nem limiares de p. Caminhos:
   - pedir ao juiz a comparação explícita de cada número com a fonte;
   - ampliar `numbers.compare`;
   - treinar o verificador local (T-02) com contradições geradas de artigos do PMC, e nunca da Tese.
5. **Memória.** Na rodada de benchmark, o código novo chega a 18,6 GB na partida e estabiliza em 16 GB. O teto do worker em `compose.wsl.yaml` subiu de 17 GB para 20 GB.
7. **Feito na tarde de 17/12 (seção 4.2.3):** itens 3 (fontes secundárias e metadados abertos) e 4 (prompt e checagem numérica), decisor v2 e regra do primeiro autor. Abertos:
   - as contradições ainda erram 34,5%, mais da metade como «indeterminada» ou «parcial» com o artigo certo;
   - as indeterminadas estão em 7,8% contra a meta de 3%;
   - medir no v3, o conjunto independente;
   - medir a reprodutibilidade com `--repeat 3`. Antes, o executor relia o cache de inferência entre as repetições, e as concordâncias medidas assim não valiam.
6. **Não fazer agora:** trocar o modelo de embeddings ou ajustar mais a fusão (seção 4.2.1).

### 6.6 Portões

| Portão | Quando | Bloqueia se |
|---|---|---|
| Unitário e regressão | Todo push | Qualquer teste falhar |
| Citações e recuperação sem LLM | Todo push | Resolução, vínculo, Hit@3 ou MRR caírem |
| Ajuste com LLM simulado ou em cache | PR para `develop` | macro-F1 de ajuste cair mais de 0,02 |
| Validação | Liberação para `main` | Qualquer meta da seção 2 de [requisitos-nota-10.md](requisitos-nota-10.md) com limite inferior abaixo do alvo |

### 6.7 Riscos e limites

- **Casos construídos fáceis demais.** Inversões geradas por LLM costumam trazer marcas («não», «ao contrário») que o modelo aprende a reconhecer. A âncora SciFact e as transformações determinísticas existem para detectar isso.
- **Circularidade.** Se o mesmo modelo gera, confere e julga, o acerto infla. Usar famílias diferentes e registrar quais.
- **Contaminação.** Artigos antigos de acesso aberto podem estar no pré-treino do LLM. Por isso a validação usa só documentos posteriores à data de corte.
- **Julgamentos interpretativos.** A diferença entre «parcial» e «sustentada» em textos de ciências humanas continua medida só de forma indireta, como já diz a seção 8 de [requisitos-nota-10.md](requisitos-nota-10.md).
- **Nota 10 automática não é validação científica.** Ela significa «todas as metas automáticas atingidas no corpus externo». A revisão humana continua sendo o uso indicado.

## 7. O que não foi medido nesta análise

- Nenhuma rodada nova com LLM foi executada, para não gastar o orçamento do provedor. Os números de classificação são das rodadas já gravadas.
- A recuperação foi medida com vetores de consulta int8 na CPU contra a coleção fp16 (seção 4.2), porque a GPU estava ocupada pelo worker. A semelhança de cosseno entre os dois embeddings fica entre 0,980 e 0,988 (O-10 de [requisitos-gpu-qualidade-custos.md](requisitos-gpu-qualidade-custos.md)).
- A interface não foi testada no navegador nesta análise. O CI já roda `check_ui_layout.py` e `check_research_workflow.py`.

## 8. Como reproduzir

Os scripts desta análise ficam em `eval/analise/` (fora do git, como o resto de `eval/`).

```sh
# Testes com cobertura, num contêiner descartável
docker run --rm -v "$PWD/backend:/src:ro" --entrypoint sh thesys-worker-rocm-wsl -c \
  'pip install -q --target /tmp/cov coverage && export PYTHONPATH=/tmp/cov && cp -r /src /tmp/t && cd /tmp/t \
   && python -m coverage run --source=thesys -m pytest -q tests && python -m coverage report'

# Métricas das rodadas com bootstrap por documento
python eval/analise/bench_metrics.py eval/bench r1 r2 r3 r4

# Benchmark de citações sem LLM
PYTHONPATH=backend python -m thesys.citation_benchmark backend/tests/fixtures/citation_benchmark.json

# Recuperação sem LLM, sobre uma cópia do banco (ver o cabeçalho do script)
python eval/analise/retrieval_bench.py eval/bench/cases.json saida.json
```

## 9. Estado da implementação (17/12/2026)

| Item | Estado | Onde |
|---|---|---|
| O-01 Fluxo único: NLI e checagem numérica nos dois fluxos; resgate de indeterminadas quando números e NLI concordam com uma leitura e há evidência literal da fonte citada | Feito | `thesys/verification.py`, `deep_analysis.py`, `judgment.py` |
| O-02 / T-04 Decisor calibrado (regressão logística sobre os sinais), troca só a confiança | Feito: v2 com todos os veredictos, ECE 0,245 → 0,035 na validação da Tese (seção 4.2.3) | `thesys/decisor.py`, `DECISOR_MODEL=/srv/thesys/decisor-v2.json` |
| O-03 Atribuição em dois estágios: lista prévia pelo melhor trecho BM25 de cada artigo (antes, pelo resumo) fundida com a agregação vetorial por artigo | Feito, ligado no perfil WSL | `retrieval.shortlist`, `RAG_ARTICLE_SHORTLIST=1` |
| Fusão BM25 + vetor com pesos iguais; tradução também na evidência das afirmações citadas | Feito (seção 4.2.1) | `retrieval.fusion_weights`, `deep_analysis.evidence_rows` |
| O-04 / R-10 Metadados abertos (OpenAlex, Crossref) com cache local e carga offline; nunca sobrescreve campo editado; origem por campo | Feito, ligado no perfil WSL | `thesys/open_metadata.py`, `OPEN_METADATA=1` |
| R-20 Ano divergente em um, só com candidato único | Feito | `citations.metadata_match` |
| O-05 Reescrita barata só nas afirmações com retomada | Feito | `extraction.py`, `LLM_REWRITE_CLAIMS=anaphora` |
| O-06 Cascata: primeira leitura com modelo barato, modelo forte só sem confirmação independente; esforço de raciocínio `low` no julgamento | Feito | `LLM_FIRST_READING_MODEL`, `LLM_REASONING_EFFORT` |
| O-07 `temperature=0` e `seed` fixos, com recuo automático se o provedor recusar; `LLM_CACHE_BYPASS=1` para medir R-42 | Feito | `llm.sampling_options` |
| O-08 BM25 com os 15 termos de maior IDF (`fts5vocab`) | Feito | `retrieval.informative_terms` |
| O-09 `RERANK_TOP` 12 no perfil de CPU | Já era o padrão | `retrieval.py` |
| O-10 Subprocesso de PDF limitado à metade do limite do contêiner; worker com 20 GiB | Feito | `pdf.py`, `compose.wsl.yaml` |
| Juiz compara cada número com a fonte; checagem numérica lê estatísticas sem unidade (OR, HR, IC, p, n, percentil) | Feito: contraditórias de 44% para 65,5% (seção 4.2.3) | `comparison.py`, `numbers.py` |
| Fontes secundárias (teses, rascunhos) fora da atribuição sem citação | Feito | `thesys/sources.py`, `UNCITED_SECONDARY` |
| Citação autor-data casa só com o primeiro autor de cada lista | Feito: obras ausentes certas de 36 para 43 em 44 | `citations.cites_author`, `CITATION_COAUTHORS` |
| Busca funda (60 candidatos da fonte citada) antes de «indeterminada» | Feito; não reduziu as indeterminadas | `deep_analysis.analyze` |
| O-11 Avaliação versionada sem IDs fixos; portões de citações e do corpus no CI | Feito | `eval/runner`, `eval/corpus`, `.github/workflows/ci-cd.yml` |
| O-12 Teste de vazão escalado pela velocidade da máquina | Feito | `test_performance_recovery.py` |
| A-09 Travas de arquivo também no Windows | Feito | `thesys/filelock.py` |
| Vazamento do benchmark interno | Corrigido: divisão por documento de origem | `thesys/case_metrics.split_side` |
| Métricas com IC por bootstrap de grupos, macro-F1, precisões, ECE, reprodutibilidade | Feito | `thesys/case_metrics.py` |
| R-01 a R-04 Corpus, divisão, gerador, cofre da validação | Ferramentas feitas; corpus em montagem | `eval/corpus/` |
| Contaminação e circularidade | Feito: `JUDGE_CUTOFF` no `split.py`; casos gerados pela família do julgador marcados `circular` | `eval/corpus/` |
| T-01, T-02, T-03 Treino de reranker, verificador e destilação na GPU (PyTorch ROCm) | Scripts feitos; treino depende do corpus | `eval/training/` |
| T-05 Medição de metadados contra o JATS | Script feito | `eval/training/metadata_eval.py` |
| T-06 Varredura de limiares no ajuste | Script feito | `eval/training/sweep.py` |
| O-13 Divisão de `api.py` e `main.tsx` | Adiado: os dois arquivos estão sendo alterados em paralelo no trabalho do chat | — |
| R-50, R-51 Coerência interna e referencial teórico | Protótipos medidos, fora do fluxo da auditoria: R-50 detecta 67,6% com 10,9% de alarme (seção 4.2.3) | `thesys/coherence.py`, `thesys/terminology.py` |

# Análise da arquitetura, testes, benchmarks e plano para a nota 10

Versão 1.0 · 17/12/2026 · Referência de código: `develop` em `4dbb311`, mais as alterações locais ainda não commitadas (layout de PDF na GPU). Complementa [requisitos-nota-10.md](requisitos-nota-10.md), [melhorias-arquitetura.md](melhorias-arquitetura.md) e [requisitos-gpu-qualidade-custos.md](requisitos-gpu-qualidade-custos.md).

Todos os números deste documento foram medidos nesta análise ou recalculados a partir de arquivos já existentes (`eval/bench/out-r*.json`, tabela `usage` do banco). Nada depende de anotação humana. Os comandos para reproduzir estão na seção 8.

## 1. Resumo

1. **O Thesys não inventa fontes e é robusto na operação.** Houve 0 fontes inventadas nas quatro rodadas. A retomada sem custo, o orçamento com reservas, a limitação adaptativa de taxa e a verificação literal das citações estão sólidas. A distância entre a nota 7 e a nota 10 não está na infraestrutura.
2. **A maior parte dos erros acontece antes do julgamento.** Dos 32 erros da rodada `r4`, 22 (69%) vêm da atribuição sem citação, da resolução da citação ou do artigo errado. Só 10 vêm do julgamento do LLM. A observação O-18 da rodada `r1` («recuperação boa, julgamento fraco») deixou de valer.
3. **A Análise profunda, que é o fluxo medido, não usa o NLI nem a checagem numérica.** Os dois recursos existem só no fluxo de auditoria (`judgment.audit_claim`). As contradições que viram «indeterminada» são o maior bloco de erros do julgamento.
4. **O benchmark interno não tem validação independente.** O corte por índice par e ímpar põe os 40 artigos e as mesmas paráfrases nos dois lados. Os 74,3% de «validação» da `r4` não medem generalização. O intervalo de 95% do acerto geral vai de 68% a 86%.
5. **O custo está 27 vezes acima da meta.** O julgamento com `sabia-4-thinking` custa cerca de US$ 0,068 por afirmação. Uma tese com 200 afirmações sairia por cerca de US$ 13,70, e a meta RNF-02 é US$ 0,50.
6. **Os requisitos da nota 10 estão certos na direção e subdimensionados no tamanho.** Para que o limite inferior do intervalo atinja as metas, são precisos cerca de 1.000 casos «sustentada» previstos e 2.400 citações, e não 1.000 casos no total. Também falta uma trilha de treino, que é o que permite usar artigos e teses da internet para melhorar o sistema, além de medi-lo.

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

RECUPERACAO_PENDENTE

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

NLI_PENDENTE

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
| O-02 / T-04 Decisor calibrado (regressão logística sobre os sinais), troca só a confiança | Feito, aguarda treino no ajuste | `thesys/decisor.py`, `DECISOR_MODEL` |
| O-03 Atribuição em dois estágios: índice de resumos fundido com a agregação vetorial por artigo | Feito, ligado no perfil WSL | `retrieval.shortlist`, `RAG_ARTICLE_SHORTLIST=1` |
| O-04 / R-10 Metadados abertos (OpenAlex, Crossref) com cache local e carga offline; nunca sobrescreve campo editado; origem por campo | Feito, ligado no perfil WSL | `thesys/open_metadata.py`, `OPEN_METADATA=1` |
| R-20 Ano divergente em um, só com candidato único | Feito | `citations.metadata_match` |
| O-05 Reescrita barata só nas afirmações com retomada | Feito | `extraction.py`, `LLM_REWRITE_CLAIMS=anaphora` |
| O-06 Cascata: primeira leitura com modelo barato, modelo forte só sem confirmação independente; esforço de raciocínio `low` no julgamento | Feito | `LLM_FIRST_READING_MODEL`, `LLM_REASONING_EFFORT` |
| O-07 `temperature=0` e `seed` fixos, com recuo automático se o provedor recusar; `LLM_CACHE_BYPASS=1` para medir R-42 | Feito | `llm.sampling_options` |
| O-08 BM25 com os 15 termos de maior IDF (`fts5vocab`) | Feito | `retrieval.informative_terms` |
| O-09 `RERANK_TOP` 12 no perfil de CPU | Já era o padrão | `retrieval.py` |
| O-10 Subprocesso de PDF limitado à metade do limite do contêiner; worker com 19 GiB | Feito | `pdf.py`, `compose.wsl.yaml` |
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
| R-50, R-51 Coerência interna e referencial teórico | Pendente (fase 6) | — |

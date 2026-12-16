# Análise da arquitetura e melhorias para classificar citações explícitas e implícitas

Versão 0.1 · 16/12/2026 · Complementa [requisitos-citacoes-implicitas.md](requisitos-citacoes-implicitas.md). Os códigos RF-xx remetem àquele documento. Os códigos M-xx são as melhorias deste.

## 1. Pipeline atual

```
PDF artigo ─ pdf.extract (PyMuPDF, OCR opcional) ─ structure.enrich (GROBID opcional) ─ retrieval.chunks
            └─ SQLite (pages, chunks, FTS5) + Qdrant (bge-m3)
PDF tese ─ segmentation.split_thesis (partes de ≤2200 caracteres + bibliografia em texto)
         ─ extraction.draft_claims (LLM marca spans, citação literal)
         ─ citations.grounded_citation / nearby_citation (regex)
         ─ citations.resolve (bibliografia em texto → metadados do corpus)
         ─ retrieval.retrieve (BM25 + vetor, RRF, reranker bge-reranker-v2-m3)
         ─ judgment.audit_claim | deep_analysis.analyze_claim
           (comparison.compare_batch, 2ª leitura, desempate, weigh_evidence)
         ─ confidence.estimate_confidence ─ audit.metrics
```

A classificação depende de cinco elos, e cada um pode falhar sozinho:

1. extrair a afirmação;
2. detectar a citação;
3. resolver a citação para um artigo da biblioteca;
4. recuperar o trecho certo;
5. julgar.

Hoje só existe medição dos elos 4 (restrito ao artigo citado) e 5. Os ganhos maiores estão nos elos 1, 2, 3 e 4 sem restrição.

## 2. Diagnóstico por camada

### 2.1 Ingestão dos artigos (`pdf.py`, `structure.py`, `retrieval.chunks`)

| Problema | Onde | Efeito na classificação |
|---|---|---|
| Os autores vêm de `pdf.metadata["author"]`, que costuma estar vazio ou errado. O GROBID é opcional. | `pdf.extract` | `resolve` e `metadata_match` dependem de autor e ano. Sem autor, a citação explícita vira "não localizada", mesmo com o artigo na biblioteca. |
| O ano é o primeiro ano que aparece nos 2.200 primeiros caracteres. | `pdf.extract` | Pega anos de submissão, copyright ou de referências da primeira página. A resolução falha. |
| Trechos de cerca de 650 tokens, sempre dentro de uma página. | `chunks` | Embedding diluído e evidência partida na quebra de página. |
| O trecho é indexado sem título, seção nem autores. | `index_vectors` | O vetor não sabe de que artigo nem de que seção o trecho vem. Isso pesa na busca sem citação. |
| As seções só são reconhecidas por títulos padrão, e o texto após "Referências" é descartado. | `HEADINGS`, `REFERENCES` | Artigos com outra estrutura viram "Corpo do documento". A primeira ocorrência de "Referências" corta o resto, mesmo quando é um sumário. |
| Tabelas e figuras viram texto corrido ou se perdem. | `get_text("blocks")` | Afirmações numéricas não encontram a tabela-fonte. |

### 2.2 Segmentação da tese (`segmentation.py`)

| Problema | Efeito |
|---|---|
| Partes de até 2.200 caracteres cortam parágrafos longos no meio. | A herança de citação (RF-02) e o contexto da afirmação se perdem na fronteira. |
| A hierarquia de seções da tese não é guardada nas partes. | Fica impossível herdar a citação pela seção ou usar o título como contexto. |
| As notas de rodapé ficam misturadas ao texto da página. | No padrão ABNT, o rodapé muitas vezes carrega a citação ("apud", "op. cit."), e ela não se liga à chamada no corpo. |
| A bibliografia é um texto único, quebrado por regex (`ENTRY_START`). | Entradas fundidas ou partidas fazem `references()` devolver a entrada errada. |
| Números sobrescritos (Vancouver) se achatam no texto ("efeito12"). | `NUMBERED_MARKER` só pega `[n]`, então as citações numéricas sobrescritas ficam invisíveis. |

### 2.3 Extração de afirmações (`extraction.py`)

- O prompt pede "afirmações factuais **explícitas**" e "o marcador literal". Ele não pede a fonte implícita nem o contexto.
- A afirmação não é descontextualizada. "Esse efeito foi maior em adultos" vai para o RAG sem dizer qual efeito, e a busca falha.
- Afirmações compostas não são divididas em afirmações atômicas. Uma parte sustentada e outra não produz `parcial` ou `indeterminada` sem explicar qual pedaço falhou.
- O pré-filtro `candidate()` e o filtro `citation_only` descartam a parte inteira antes do LLM.

### 2.4 Detecção e resolução de citações (`citations.py`)

- Tudo é feito por regex, a cada afirmação, sobre a bibliografia em texto. Não existe uma tabela persistente que ligue cada entrada da bibliografia a um artigo do corpus.
- Casos não cobertos: sobrescritos, rodapés, "ibid." e "op. cit.", "et al." sem ano, menção autoral, citação de citação ("apud") com a fonte primária ausente, sobrenomes compostos e partículas ("de", "van der") e iniciais.
- `metadata_match` usa só o primeiro sobrenome e o ano, o que gera falsos positivos entre autores homônimos.
- Não existe um relatório de **cobertura da bibliografia** (entradas com PDF na biblioteca versus ausentes). Ele é o que explica a maior parte dos casos "fonte não disponível".

### 2.5 Recuperação (`retrieval.py`)

- **Candidatos:** `candidate_limit` de 20 basta para um artigo, mas é pouco para a biblioteca inteira.
- **RRF sem pesos:** BM25 e vetor pesam igual. Para afirmações parafraseadas, o vetor deveria pesar mais.
- **BM25:** usa FTS5 `unicode61` sem stemming, então "inibição" e "inibir" não se casam. As 40 palavras de afirmação mais trecho viram um OR amplo e ruidoso.
- **Ranking por trecho:** não há agregação por documento, então um artigo longo domina o top‑k.
- **Sem pontuação absoluta:** a decisão "nenhuma fonte na biblioteca" precisa de um limiar calibrado sobre `rerank_score`, e com o reranker desligado esse score não existe.
- **Idioma:** tese em português e artigos em inglês. O vetor bge-m3 cruza idiomas, mas o BM25 não.
- **Fonte secundária:** um trecho da introdução de um artigo que cita outro autor é tratado como evidência original. O sistema confirma uma afirmação com uma fonte que só repete outra.
- **Passagens:** `focused_passages` escolhe a janela por contagem de termos. Na busca sem citação, deveria escolher pelo reranker.

### 2.6 Julgamento (`comparison.py`, `judgment.py`, `deep_analysis.py`)

- Há dois fluxos paralelos (`audit_claim` e `analyze_claim`) com regras diferentes de busca, orçamento (16.500 contra 6.800 bytes), tamanho de passagem e ponderação. Qualquer melhoria precisa ser feita duas vezes.
- O julgamento mistura duas perguntas: "a fonte citada sustenta?" (fidelidade) e "existe fonte que sustente?" (atribuição).
- O LLM não recebe o contexto da afirmação na tese (frases anteriores, título da seção) nem a seção de origem de cada trecho da fonte (Resultados, Introdução).
- `weigh_evidence` decide com regras fixas e não usa a pontuação da recuperação.
- A confiança é heurística até haver calibração (`calibration.py` existe, mas depende do benchmark).

### 2.7 Avaliação (`benchmark.py`)

- O recall é medido só sobre `cited_documents`, nunca sobre a biblioteca inteira.
- Faltam métricas por elo: detecção de citação, resolução, extração de afirmações e atribuição implícita.
- Não há um conjunto de regressão fixo rodando no CI. Só existem testes unitários.
- Não ficam registros por afirmação da busca (consulta, candidatos, ranks e scores) para explicar um erro.

## 3. Melhorias

As prioridades são: **P0**, para destravar a classificação; **P1**, com ganho alto; **P2**, para refinar. "Conflito" indica se a melhoria toca código que o agente das citações implícitas está alterando.

### 3.1 Ingestão e metadados

- **M-01 (P0) Metadados confiáveis.** Tornar o GROBID padrão no `compose.yaml`, com `consolidateHeader=1` quando houver Crossref permitido. Usar `crossref.py` para completar autores e ano pelo DOI. Marcar para revisão os artigos sem autor ou ano e mostrar isso na Biblioteca. *Sem conflito.*
- **M-02 (P1) Trechos menores com contexto.** Trechos de 200 a 300 tokens, com sobreposição, que atravessam a quebra de página e guardam um "pai" de cerca de 1.000 tokens para o julgamento. Recuperar pelo trecho pequeno e entregar o pai ao LLM.
- **M-03 (P1) Embedding contextual.** Indexar `título · autores · ano · seção · texto` em vez do texto puro. Reindexar com `reindex.py` e uma nova `COLLECTION`.
- **M-04 (P1) Índice de resumos.** Uma coleção à parte, com um vetor por artigo (título, resumo e palavras-chave), para escolher artigos na busca sem citação antes de descer aos trechos.
- **M-05 (P2) Tabelas.** Extrair tabelas com `page.find_tables()` e indexá-las como trechos próprios, marcados como tipo tabela.
- **M-06 (P2) Seção de cada trecho.** Usar as seções do GROBID quando disponíveis e marcar cada trecho como `intro`, `metodos`, `resultados`, `discussao` ou `outro`. É a base de M-17.

### 3.2 Tese: segmentação e bibliografia

- **M-07 (P0) Bibliografia estruturada e ligada ao corpus.** Processar a seção de referências da tese pelo GROBID (`processCitationList`) ou pelo parser atual como alternativa. Gravar uma tabela `thesis_references(audit, key, autores, ano, titulo, doi, document_id, status)` e fazer a ligação com o corpus **uma vez**, por DOI, título fuzzy e autor mais ano. `resolve` passa a consultar essa tabela. A interface ganha o relatório de cobertura da bibliografia. *Conflito baixo: RF-03 deve consultar a mesma tabela. Combine com o outro agente.*
- **M-08 (P0) Segmentação por parágrafo com hierarquia.** Cada parte passa a ser um parágrafo inteiro (ou vários, até o limite) e carrega `section_path` ("2 › 2.3 Autoeficácia"), `paragraph_index` e o texto do parágrafo anterior. É pré-requisito de RF-02. *Conflito: verifique se o outro agente já implementou isso.*
- **M-09 (P1) Sobrescritos e rodapés.** Usar `get_text("dict")` para ler o tamanho e a posição de cada trecho. Converter números sobrescritos em marcadores `[n]` e ligar as chamadas de rodapé ao texto da nota. Tratar "ibid." e "op. cit." herdando a citação anterior.
- **M-10 (P1) Citação de citação ("apud").** Registrar a fonte primária e a fonte consultada. Verificar contra a consultada, que está na biblioteca, e sinalizar que a primária não foi conferida.

### 3.3 Extração de afirmações

- **M-11 (P0) Descontextualização.** No mesmo passo de extração, o LLM devolve `claim_standalone`, uma reescrita da afirmação com pronomes e anáforas resolvidos pelo contexto do parágrafo e da seção. `claim_standalone` é a consulta do RAG. `quote` continua literal, para ancorar a afirmação no PDF. Esse é o maior ganho isolado para citações implícitas.
- **M-12 (P1) Atomização.** Dividir as afirmações compostas em afirmações atômicas com o mesmo `quote`, julgá-las separadamente e agregar o resultado (todas sustentadas, alguma parcial, alguma contraditória). O relatório mostra qual parte falhou.
- **M-13 (P1) Tipo de afirmação.** Classificar cada afirmação em `empirica`, `numerica`, `definicao`, `teorica`, `metodologica` ou `opiniao do autor`. A opinião do próprio autor não exige fonte e não deve virar "sem atribuição". O tipo também escolhe a estratégia de busca (M-18).
- **M-14 (P1) Extração também de afirmações sem marcador.** Equivale a RF-10. *Conflito: está com o outro agente.*

### 3.4 Recuperação

- **M-15 (P0) Busca em dois estágios na biblioteca inteira.**
  1. Escolher 5 a 10 artigos candidatos pelo índice de resumos (M-04), pela busca híbrida agregada por documento (soma ou máximo dos scores) e pelas fontes já citadas no mesmo parágrafo ou seção.
  2. Buscar os trechos dentro desses artigos, com `candidate_limit` de 50 e reranker.

  Devolver um score por documento e por trecho para os limiares de RF-04.
- **M-16 (P0) Pontuação calibrável.** Exigir o reranker em produção, ou um score vetorial normalizado quando ele estiver desligado. Expor `rerank_score`, a margem entre o 1º e o 2º documento e a fração de termos cobertos. Calibrar com o benchmark de M-27.
- **M-17 (P1) Penalizar a fonte secundária.** Quando o trecho recuperado contém um marcador de citação de terceiros ou vem da introdução ou da revisão (M-06), reduzir o peso e informar o LLM. Para afirmações empíricas, preferir Resultados.
- **M-18 (P1) Consultas múltiplas.** Gerar a afirmação descontextualizada (M-11), uma tradução para o inglês quando a biblioteca é majoritariamente em inglês (só para o BM25) e, se necessário, uma frase hipotética de fonte (HyDE). Combinar as três buscas por RRF.
- **M-19 (P1) BM25 melhor.** Montar a consulta com os 12 a 15 termos mais raros (IDF) em vez de 40 termos em OR. Considerar o tokenizer `porter` para o inglês, e para o português um stemmer aplicado antes da indexação.
- **M-20 (P2) RRF com pesos.** Ajustar os pesos de BM25 e vetor e o `k` do RRF pelo benchmark. Avaliar os vetores esparsos do bge-m3 no lugar do FTS5.
- **M-21 (P2) Passagem escolhida pelo reranker.** Em `focused_passages`, reranquear todas as janelas, não só a primeira e a última.

### 3.5 Julgamento

- **M-22 (P0) Fluxo único.** Unificar `audit_claim` e `analyze_claim` em `verify_claim(run, claim, mode)`, com etapas declaradas: resolver fonte, recuperar, julgar, ponderar, pontuar confiança. Acaba a duplicação e cada etapa ganha um teste. *Conflito alto: combine com o outro agente antes de começar, ou faça logo depois do merge dele.*
- **M-23 (P0) Separar atribuição e fidelidade.** Gravar duas saídas por afirmação:
  - `attribution`: a fonte (citada, herdada ou inferida) e a confiança da atribuição;
  - `support`: o veredito atual em relação a essa fonte.

  As métricas e a interface usam as duas. Evita acusar a tese por fontes que ela não citou.
- **M-24 (P1) Mais contexto no julgamento.** Enviar ao LLM a afirmação descontextualizada, o parágrafo da tese, a seção de cada trecho da fonte e o tipo de afirmação. Pedir a avaliação por afirmação atômica.
- **M-25 (P1) Etapa NLI barata antes do LLM.** Um modelo NLI multilíngue local pontua cada par de afirmação e trecho como confirma, contradiz ou neutro. Pares todos neutros com score baixo viram indeterminados ou "sem atribuição" sem gastar o LLM. Pares divergentes do LLM disparam a segunda leitura.
- **M-26 (P2) Verificação numérica estruturada.** Extrair valor, unidade, população e medida da afirmação e da fonte e comparar de forma determinística. Hoje existem só `NUMBERS` e `point_rates`.

### 3.6 Avaliação e observabilidade

- **M-27 (P0) Benchmark da biblioteca inteira.** Um modo do `benchmark.py` que apaga a citação de afirmações com citação explícita resolvida, busca na biblioteca inteira e reporta Hit@1, Hit@3 e Hit@5 por documento, MRR, Recall@k de página e a distribuição de scores dos casos com e sem fonte. Dá centenas de casos rotulados sem anotação.
- **M-28 (P0) Métricas por elo.** Precisão e recall da detecção de citação, acurácia da resolução, recall da extração de afirmações, acurácia da atribuição implícita e macro-F1 do veredito. Um relatório só, com intervalo de confiança por bootstrap (já existente).
- **M-29 (P1) Registro da busca por afirmação.** Gravar no resultado `retrieval_trace`: consultas, candidatos, ranks, scores e a etapa que decidiu. Mostrar na interface em modo diagnóstico. Sem isso, não dá para depurar os erros.
- **M-30 (P1) Regressão no CI.** Um projeto pequeno de teste, com 10 artigos de acesso aberto e uma tese sintética com casos explícitos, herdados, de menção autoral e sem fonte. Rodar M-27 e M-28 com o LLM simulado e cache fixo e bloquear o merge se Hit@3 ou a acurácia de resolução caírem.
- **M-31 (P1) Correções humanas como dados.** As revisões do pesquisador (fonte trocada, veredito corrigido) alimentam `--from-reviews` automaticamente e ajustam os limiares de M-16.
- **M-32 (P2) Comparação de configurações.** Um script que roda M-27 variando modelo de embedding, tamanho de trecho, reranker e pesos do RRF, e gera uma tabela comparativa.

## 4. Ordem sugerida

| Ordem | Melhorias | Por quê |
|---|---|---|
| 1 | M-27, M-28, M-29 | Medir antes de mudar. Esta é a linha de base para todas as outras. |
| 2 | M-01, M-07 | A maior parte das falhas em citações explícitas vem da resolução. É barato e não usa LLM. |
| 3 | M-08, M-11, M-13 | Destravam RF-02 e RF-04 do outro agente e a busca das afirmações implícitas. |
| 4 | M-15, M-16, M-03, M-02 | Busca na biblioteca inteira com score calibrável. Exige reindexação. |
| 5 | M-22, M-23 | Refatoração do julgamento, depois do merge das citações implícitas. |
| 6 | M-09, M-10, M-12, M-17, M-18, M-19, M-24, M-25 | Ganhos específicos, cada um medido pelo benchmark. |
| 7 | M-05, M-06, M-20, M-21, M-26, M-30, M-31, M-32 | Refinamento e manutenção. |

## 5. Coordenação com o agente das citações implícitas

- **Contratos a acertar antes:** o formato de `citation_origin` (RF-01), da tabela `thesis_references` (M-07) e de `section_path` e `paragraph_index` (M-08). Os dois lados precisam usar os mesmos campos.
- **Esperar o merge dele:** M-22 e M-23 reescrevem `judgment.py` e `deep_analysis.py`. Só comecem depois.
- **Pode começar já, sem conflito:** M-01, M-27, M-28 e M-29 tocam arquivos que o outro agente não está alterando (`pdf.py`, `structure.py`, `benchmark.py`, a gravação do resultado).

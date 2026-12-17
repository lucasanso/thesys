# Requisitos: GPU local, qualidade de classificação e custo da LLM

Versão 0.2 · 17/12/2026 · Complementa [requisitos-desempenho-tolerancia-falhas.md](requisitos-desempenho-tolerancia-falhas.md) e [local-amd.md](local-amd.md). Referência de código: `develop` depois de `5588071`.

## 1. Contexto

O Thesys passou a rodar localmente numa máquina Windows 10 com Docker Desktop (WSL2), Ryzen 5 5500X3D (12 threads), 32 GB de RAM e Radeon RX 9070 XT (`gfx1201`). A LLM continua na Maritaca (`sabia-4-thinking` no julgamento). Este documento registra o que foi observado ao migrar o perfil AMD para essa máquina e ao rodar a avaliação de 140 casos (`eval/bench/run.py`, tag `r1`). Também lista as mudanças necessárias, com o estado de cada uma.

Estado: **Feito** (está neste commit), **Pendente** (requisito aberto) ou **Investigar**.

## 2. Observações

### 2.1 GPU no Windows/WSL2

| # | Observação | Evidência |
|---|---|---|
| O-01 | O `compose.amd.yaml` não sobe no Docker Desktop: no WSL2 não existem `/dev/kfd` nem `/dev/dri`. A GPU chega como `/dev/dxg`. | `ls /dev/kfd /dev/dri` falha no container; `/dev/dxg` existe. |
| O-02 | A imagem `rocm/pytorch:rocm7.2.4` não enxerga a GPU no WSL sem o `librocdxg` da AMD (`rocdxg-roct_1.2.2`) e sem `HSA_ENABLE_DXG_DETECTION=1`. O `amdgpu-install --usecase=wsl` não existe na versão 7.2.4. | Com o pacote, o `rocminfo` lista `gfx1201 / AMD Radeon RX 9070 XT`. |
| O-03 | O serviço `ocr-rocm` caía porque o `torch` chama `getpass.getuser()` e o UID 10001 não tem entrada em `/etc/passwd`. | `KeyError: 'getpwuid(): uid not found: 10001'`. Corrigido com `USER=thesys`. |
| O-04 | O MIGraphX **recompila o modelo a cada formato de entrada novo**, cerca de 2 a 3 min (int8) ou 8 a 17 min (fp16) por formato. Com lotes de tamanho variável, a GPU ficava mais lenta que a CPU. | A reindexação ficou parada em 7.328 trechos enquanto apareciam várias linhas `Model Compile: Begin`. |
| O-05 | Com os modelos **int8** (`model_quantized.onnx`, `model_int8.onnx`), o MIGraphX roda praticamente na CPU. | Reranker int8, lote 8×512: 17,8 s na GPU contra 21,2 s na CPU. |
| O-06 | Com os modelos **fp16**, a GPU é cerca de 400× mais rápida. | Embedding fp16, lote 8×512: 0,05 s. Reranker fp16: 40 pares em 0,5 s. |
| O-07 | O MIGraphX mantém **um único formato compilado ativo por sessão**. Alternar entre 512 e 1024 tokens recarrega o programa do cache, cerca de 10 s por troca. | A reindexação foi de ~20 para ~880 trechos/min ao usar só 8×1024. |
| O-08 | O formato 8×1536 é cerca de 80× mais lento que 8×1024 nessa GPU. | 8×1024: 0,12 s; 8×1536: 9,5 s por lote. |
| O-09 | Distribuição dos 7.260 textos indexados: mediana de 421 tokens, p90 de 784, máximo de 2.589. 26,5% passam de 512 tokens, 3,6% (261) passam de 1.024 e em 100 (1,4%) o próprio trecho passa do limite. | Contagem com o tokenizer do bge-m3 sobre `index_texts`. |
| O-10 | A semelhança de cosseno entre o embedding fp16 na GPU (com preenchimento) e o int8 na CPU fica entre 0,980 e 0,988. | 5 textos de tamanhos variados. |
| O-11 | O cache do MIGraphX (`ORT_MIGRAPHX_MODEL_CACHE_PATH`) funciona, mas exige que a pasta exista. Sem ela, a compilação termina e a gravação falha. | `write_buffer: Failure opening file: /srv/models/migraphx/...mxr`. |
| O-12 | A carga do modelo compilado custa de 10 a 30 s na primeira chamada de cada processo. | Primeira chamada do reranker: 20,6 s; as seguintes, 0,5 s. |
| O-13 | A VM do Docker fica no limite padrão de cerca de 16 GB. A reindexação usa de 9 a 10 GB e um segundo processo com os modelos fp16 leva a máquina ao swap. | `vmmem` em 15,7 GB e 2 GB livres no Windows. |

### 2.2 Índice

| # | Observação | Evidência |
|---|---|---|
| O-14 | `clear_vectors` apagava os vetores do documento em **todas** as coleções `thesys_chunks_v1_*`, não só na coleção do modelo atual. Uma reindexação com outro modelo destruía a coleção anterior. | A coleção int8 caiu de 7.328 para 7.252 pontos. |
| O-15 | Reindexação completa na GPU: 188 artigos e 8.952 trechos em 11,6 min, na coleção `thesys_chunks_v1_a2fffa325f`. | Saída do `thesys.reindex`. |
| O-16 | `index_check` no projeto Tese: 32 problemas. São 28 "busca vetorial achou N de N trechos pelo próprio texto", 3 PDFs com páginas para revisão e 1 PDF com páginas quase sem texto. | **Investigar** O-16: a checagem consulta o texto cru do trecho, mas o índice guarda o texto com contexto. |
| O-17 | O projeto "Benchmark SciFact dev" (50 artigos) não foi reindexado na coleção fp16 e aparece com 0 vetores. | `index_check`: 53 problemas nesse projeto. |

### 2.3 Avaliação de 140 casos (`r1`)

Configuração: embedding e reranker fp16 na GPU com no máximo 1.024 tokens, `sabia-4-thinking`, `LLM_CONCURRENCY=2`, `THREADS=2`. Duração: 18 min 52 s.

| Tipo | n | Acerto | Artigo localizado | Artigo errado | Erro do provedor | Vereditos |
|---|---|---|---|---|---|---|
| Sem fonte | 20 | **20 (100%)** | — | 0 | 0 | 20 sem atribuição; 0 fontes inventadas |
| Sustentada com citação | 40 | **27 (67,5%)** | 33 | 1 | 2 | 19 sustentada, 9 parcial, 8 indeterminada, 2 fonte não disponível |
| Sustentada sem citação | 40 | **23 (57,5%)** | — | 7 | 1 | 24 sustentada, 6 parcial, 9 sem atribuição |
| Contraditória com citação | 40 | **20 (50%)** | 34 | 1 | 1 | 21 contraditória, 13 indeterminada, 2 sustentada (falsa), 1 parcial, 2 fonte não disponível |
| **Total** | 140 | **90 (64,3%)** | | **9** | **4** | |

| # | Observação |
|---|---|
| O-18 | **Recuperação boa e julgamento fraco.** Com citação, o artigo certo foi localizado em 67 de 80 casos, mas 21 deles terminaram em "indeterminada". É o maior vazamento de acerto. |
| O-19 | Só metade das contradições foi detectada (20/40). A detecção de contradição é a capacidade mais valiosa numa revisão de tese. |
| O-20 | Sem citação, a busca errou o artigo em 7 de 40 casos e não atribuiu em 9. A recuperação na biblioteca inteira é o gargalo desse grupo. |
| O-21 | Nenhuma fonte foi inventada e houve 0 contradições falsas. O sistema erra por cautela, não por alucinação. |
| O-22 | Apareceu uma vez `Semantic retrieval failed ... type=ValueError` durante a avaliação. **Investigar** se algum caso caiu na busca só lexical. |
| O-23 | Não há linha de base comparável dessa avaliação antes da migração (Codespace, int8, índice com cerca de 7.200 trechos). |

### 2.4 Requisições à Maritaca e custo

| # | Observação | Evidência |
|---|---|---|
| O-24 | A conta atual devolve **HTTP 429 em rajadas** com 4 ou 8 chamadas simultâneas. Com 2, os 429 ficam esporádicos. | Por minuto, com 4 simultâneas: 21 a 67 recusas e 8 a 17 sucessos. Com 2: 0 a 7 recusas e 7 a 10 sucessos. |
| O-25 | Fora do modo auditoria, `llm.request` faz 3 tentativas com espera de `2**attempt` (~1 s e ~2 s) e ignora o `Retry-After`. Uma rajada de 429 esgota as tentativas em segundos e vira `ProviderError` (4 casos da `r1`). | `llm.py`, linhas 460 a 498. |
| O-26 | No modo auditoria, o 429 já é tratado melhor: respeita o `Retry-After` (`provider_recovery.retry_after`), reagenda com `RetryLater` e abre o disjuntor depois de falhas repetidas. | `llm.py`, ramo `auditing`. |
| O-27 | O semáforo `request_slots(LLM_CONCURRENCY)` é **fixo e por processo**. A API e o worker somam seus limites, e nada se adapta ao limite real do provedor. | `llm.py`, linha 78. |
| O-28 | Julgamento com `sabia-4-thinking`: cerca de 7 s de latência média com 4 simultâneas e cerca de 19 s sob rajada de 429. | Tabela `usage`. |
| O-29 | Custo registrado pelo Thesys: **US$ 9,57 em 251 chamadas bem-sucedidas** (cerca de US$ 0,038 por chamada) nas três tentativas da `r1`. A estimativa anterior era de cerca de R$ 6 por rodada. O valor vem das tarifas do `.env` (`LLM_PRICE_INPUT=5`, `LLM_PRICE_OUTPUT=40` por milhão de tokens), não da fatura. | Tabela `usage`. |
| O-30 | `LLM_BUDGET_USD` está acima do valor real dos créditos disponíveis, então o freio de orçamento não protege a conta. | `.env`. |
| O-31 | O chat usa o mesmo `LLM_MODEL` (thinking) do julgamento. Não existe modelo separado para o chat. | `llm.py`, linha 150: só `LLM_CLAIMS_MODEL` é separado. |

## 3. Requisitos de execução na GPU

**RF-G01 Perfil WSL2.** Feito. `compose.wsl.yaml` adapta o perfil AMD ao Docker Desktop:
- `/dev/dxg` e `/usr/lib/wsl` montados no worker, na API e no OCR;
- `librocdxg` (`rocdxg-roct_1.2.2`) instalado nas imagens derivadas;
- `HSA_ENABLE_DXG_DETECTION=1` e `USER=thesys` no OCR.

Uso: `docker compose -p thesys-amd -f compose.yaml -f compose.wsl.yaml up -d --build --wait`.

**RF-G02 Formato fixo para o MIGraphX.** Feito. `model_batches.FixedShapeSession` completa cada chamada até lotes de `MIGRAPHX_BATCH` (padrão 8) e um único comprimento `MIGRAPHX_LENGTHS` (padrão 1024). Os tokens de enchimento recebem `attention_mask=0` e as saídas são cortadas de volta ao tamanho real. Só atua quando o provedor selecionado é o MIGraphX; na CPU, nada muda. Critério: nenhuma linha `Model Compile: Begin` depois da primeira compilação de cada modelo.

**RF-G03 Variante fp16 na GPU.** Feito. `EMBEDDING_ONNX_FILE=onnx/model_fp16.onnx` e `RERANKER_MODEL=BAAI/bge-reranker-v2-m3-fp16`, com o reranker registrado como modelo customizado do fastembed. O int8 continua como padrão na CPU.

**RF-G04 Coleção por variante.** Feito. Outro arquivo ONNX de embedding gera outra coleção (`EMBEDDING_KEY` no hash de `COLLECTION`) e outra chave no cache local de vetores. Trocar de variante não mistura vetores.

**RF-G05 Limpeza restrita à coleção atual.** Feito. `clear_vectors(..., current_only=True)` na reindexação. A exclusão de documento continua limpando todas as coleções. Corrige O-14.

**RF-G06 Trecho preservado no limite de tokens.** Feito. `retrieval.fit_token_budget`: quando o texto com contexto passa do limite da GPU, ele cai primeiro para seção + trecho e, se ainda passar, para o trecho sozinho. Afeta os 3,6% de textos longos (O-09).

**RF-G07 Cache de compilação persistente.** Feito. `ORT_MIGRAPHX_MODEL_CACHE_PATH=/srv/models/migraphx` no volume `models`; a imagem do perfil WSL já cria a pasta (O-11).

**RF-G08 Pré-aquecimento.** Feito (`retrieval.prewarm`, só no worker). Na subida, o worker e a API carregam o embedding e o reranker com uma chamada fictícia antes do healthcheck passar. Assim a primeira pergunta do usuário não paga de 10 a 30 s (O-12).

**RF-G09 Memória da VM.** Feito: `.wslconfig` com 24 GB e limites de 16 GB (worker) e 8 GB (API). Documentar `.wslconfig` com `memory=24GB` para o perfil GPU, ou carregar os modelos só no worker e fazer a API delegar o embedding das consultas a ele (O-13).

**RF-G10 Documentação.** Feito (seção Windows/WSL2 do `local-amd.md`). Acrescentar ao `local-amd.md` uma seção Windows/WSL2 com O-01 a O-13.

## 4. Requisitos de requisições à LLM e tolerância a falhas

**RF-L01 Controle de vazão adaptativo (AIMD).** Feito (`rate_limit.py`). Substituir o semáforo fixo de `request_slots` por um limitador compartilhado no processo:
- começa em `LLM_CONCURRENCY`;
- **a cada 429, reduz a concorrência pela metade** (mínimo 1) e pausa todas as chamadas pelo `Retry-After` ou por 5 a 30 s com jitter;
- **a cada N sucessos seguidos** (`LLM_AIMD_RECOVER`, padrão 20), sobe 1 até o teto `LLM_CONCURRENCY_MAX`;
- registra a concorrência efetiva na telemetria.

Critério: a avaliação de 140 casos com `LLM_CONCURRENCY_MAX=8` termina com 0 `ProviderError` e com vazão maior ou igual à da execução fixa em 2.

**RF-L02 Limite por minuto.** Feito para `LLM_RPM` (900 no tier de 1.000 req/min); `LLM_TPM` segue pendente. `LLM_RPM` e `LLM_TPM` opcionais (token bucket), para espaçar as chamadas antes de bater no limite do provedor em vez de reagir depois do 429. Os valores vêm do painel da Maritaca.

**RF-L03 Mesma política de nova tentativa fora da auditoria.** Feito (timeouts continuam com 3 tentativas, para o chat não esperar minutos). O chat e o benchmark passam a usar a mesma recuperação da auditoria:
- respeitam o `Retry-After`;
- esperam com backoff exponencial e jitter até 60 s;
- fazem até `LLM_MAX_RETRIES` tentativas (padrão 6) para 429 e 5xx.

Corrige O-25.

**RF-L04 Limite entre processos.** Feito: a pausa depois de um 429 fica na tabela `llm_throttle`, lida pela API e pelo worker. A API e o worker compartilham o orçamento de requisições, com um contador em SQLite por janela de tempo ou com um único processo fazendo as chamadas. Assim o chat não estoura o limite durante uma auditoria (O-27).

**RF-L05 Tolerância a falhas: estado atual.** Avaliação: **adequada depois deste commit** (antes: parcialmente adequada). Um 429 não conta mais para o disjuntor.
- A auditoria preserva o progresso, reagenda com `Retry-After`, abre o disjuntor (`LLM_BREAKER_FAILURES`) e cobra reserva conservadora quando o provedor não devolve o uso.
- Falta igualar o chat e os scripts à auditoria (RF-L03) e evitar que 429 em rajada contem como falha do disjuntor. Um 429 é limite, não indisponibilidade.

Critério: um 429 nunca transforma uma afirmação em erro definitivo enquanto houver orçamento e tempo.

**RF-L06 Não pagar duas vezes.** Já existe parcialmente no `inference_cache`. Pendente: confirmar no benchmark que uma rodada repetida com a mesma tag reaproveita 100% das respostas bem-sucedidas e cobra US$ 0 por elas.

## 5. Requisitos de qualidade da classificação

**RF-Q01 Linha de base.** Pendente. Rodar a mesma avaliação (`r0`) na configuração anterior (CPU, int8) para separar o efeito da migração do efeito das correções (O-23). Toda mudança desta seção é aceita só se melhorar o acerto geral sem aumentar "fonte inventada" nem "sustentada falsa".

**RF-Q02 Reduzir "indeterminada" com evidência localizada.** Pendente. Prioridade alta. Para os 21 casos do O-18:
1. registrar no resultado o motivo da indeterminação (evidência insuficiente, conflito entre leituras, confiança abaixo do limiar ou NLI neutro);
2. revisar o prompt de julgamento e a calibração (`LLM_VERDICT_CALIBRATION`) pelos motivos encontrados;
3. aumentar a evidência entregue ao julgamento quando o artigo foi localizado (mais trechos vizinhos ou leitura `whole` quando couber).

Critério: menos da metade das indeterminações atuais nos casos com o artigo localizado, sem aumentar "sustentada falsa".

**RF-Q03 Detecção de contradição.** Feito: NLI `Xenova/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7` validado sem inversões, na GPU com formato fixo 8×320 (~0,1 s). Também é ele que permite ao chat aceitar paráfrases verificadas. Ligar o NLI local (`NLI_MODEL`) na GPU como sinal adicional de contradição e medir o acerto do grupo "contraditória com citação" (hoje 50%). O NLI roda localmente, sem custo de API.

**RF-Q04 Recuperação sem citação.** Feito na configuração do perfil GPU: `RERANK_TOP=30`, `ARTICLE_SHORTLIST=12` (teto do código subiu para 20). Na GPU o reranker custa pouco, então:
- testar `RERANK_TOP` de 12 para 30 e para 50;
- testar `ARTICLE_SHORTLIST` de 8 para 10 e ampliar o teto do código;
- medir artigo errado e "sem atribuição" no grupo "sustentada sem citação" (hoje 7 e 9 de 40).

**RF-Q05 Reescrita da afirmação.** Investigar. O perfil AMD fixa `LLM_REWRITE_CLAIMS=0`. Medir o ganho de recuperação com a reescrita ligada contra o custo de uma chamada extra por afirmação, com o modelo de extração mais barato.

**RF-Q06 Erro na busca semântica.** Investigar o `ValueError` de O-22 e registrar quantos casos caíram no fallback lexical (`--max-fallback`, já previsto no `benchmark.md`).

**RF-Q07 Checagem do índice.** Feito: a sonda consulta com o trecho inteiro e aceita os 10 primeiros, porque os trechos se sobrepõem. Ajustar o `index_check` para consultar com o mesmo texto indexado (`index_texts` + `fit_token_budget`), para que a checagem só acuse problemas reais.

**RF-Q08 PDFs com páginas sem texto.** Pendente. Reprocessar com OCR na GPU os PDFs marcados pelo `index_check` e confirmar que as páginas deixam de ficar "para revisão".

**RF-Q09 Projeto de benchmark.** Pendente. Reindexar o projeto "Benchmark SciFact dev" na coleção fp16 (O-17).

## 6. Requisitos de custo

**RF-C01 Tarifas reais.** Pendente, ação do operador. Conferir no painel da Maritaca as tarifas do `sabia-4-thinking` e do modelo de extração e atualizar `LLM_PRICE_*` e `LLM_CLAIMS_PRICE_*`. Sem isso, o custo registrado (O-29) não corresponde à fatura.

**RF-C02 Orçamento igual aos créditos.** Pendente, ação do operador. `LLM_BUDGET_USD` igual ao valor real dos créditos em dólar, com folga para as reservas (O-30).

**RF-C03 Custo por afirmação no relatório.** Feito no `run_report` (custo por etapa, custo médio e chamadas por afirmação). O relatório da auditoria e o do benchmark mostram custo total, custo médio por afirmação e por tipo de chamada (extração, reescrita, julgamento, segunda leitura, desambiguação). É a base para decidir as otimizações abaixo.

**RF-C04 Modelo do chat separado.** Feito: `LLM_CHAT_MODEL=sabiazinho-4` no perfil GPU. A variável `LLM_CHAT_MODEL` permite usar um modelo mais barato e rápido no chat, mantendo o thinking no julgamento (O-31).

**RF-C05 Menos chamadas por afirmação.** Pendente. Aplicar e medir os itens do RF-P07 de [requisitos-desempenho-tolerancia-falhas.md](requisitos-desempenho-tolerancia-falhas.md), com foco em custo:
- segunda leitura só quando a primeira for indeterminada ou de baixa confiança;
- desambiguação que para no primeiro veredito conclusivo;
- fontes complementares fora do caminho crítico.

Critério: custo por afirmação menor, com acerto igual ou maior no benchmark.

**RF-C06 Orçamento de tokens de entrada.** Investigar. `LLM_MAX_INPUT=36000` permite ler o artigo inteiro em cada julgamento. Medir acerto e custo com 12 mil, 24 mil e 36 mil tokens de entrada.

## 7. Ordem sugerida

1. RF-C01 e RF-C02 (operador, sem código).
2. RF-L01 e RF-L03 (controle de vazão e novas tentativas), porque sem isso cada benchmark perde casos para 429.
3. RF-Q01 (linha de base) e RF-Q06.
4. RF-Q04 (só configuração) e RF-Q03.
5. RF-Q02, o maior ganho de acerto.
6. RF-C03 a RF-C06.
7. RF-G07 a RF-G10.

## 8. Velocidade medida depois das mudanças (17/12/2026)

| Fluxo | Antes | Depois | O que mudou |
|---|---|---|---|
| Chat, 1ª pergunta depois de reiniciar | 87–110 s | **9,3 s** | pré-aquecimento até os três modelos responderem rápido |
| Chat, perguntas seguintes | 20–36 s | **6,6–9,8 s** | `sabiazinho-4` no chat (LLM: 15–20 s → 4–7 s) e NLI na GPU (19–27 s → 0,1 s) |
| Análise profunda, texto com 9 afirmações | vários minutos | **46–62 s** | 16 afirmações em paralelo e de 8 a 32 chamadas simultâneas à Maritaca |

Medido pela API, do jeito que a interface usa. No chat, o resto do tempo é a chamada à Maritaca (4–8 s); busca, rerank e NLI somam menos de 1,5 s.

Falhas encontradas nos testes de ponta a ponta e corrigidas neste commit:
- o chat quebrava com `ValueError` sempre que a verificação de números era acionada (`numbers_in` esperava 2 valores e recebia 3);
- sem NLI, o verificador do chat rejeitava todas as frases parafraseadas e respondia "sem cobertura";
- o NLI rodava com 1 thread (`onnx_threads()` dividia 12 CPUs por 16 afirmações paralelas);
- a API e o worker morriam por falta de memória (OOM) quando os dois pré-aqueciam os modelos;
- um registro duplicado do modelo de embedding quando duas threads o carregavam ao mesmo tempo.

## 9. Avaliação de 140 casos depois das mudanças (`r2`)

| | `r1` (16/12) | `r2` (17/12) |
|---|---|---|
| Acerto geral | 90/140 (64,3%) | **93/140 (66,4%)** |
| Sem fonte | 20/20 | 20/20 |
| Sustentada com citação | 27/40 | **29/40** |
| Sustentada sem citação | 23/40 | **25/40** |
| Contraditória com citação | 20/40 | 19/40 |
| Artigo errado | 9 | 9 |
| Erros do provedor | 4 | **0** |
| Duração | 18 min 52 s | **6 min 23 s** |
| Custo registrado (tarifas do `.env`) | US$ 9,57 em 251 chamadas* | US$ 8,10 em 159 chamadas |

\* Inclui as tentativas interrompidas por 429.

A detecção de contradição não melhorou: 16 casos com o artigo certo ainda terminam em "indeterminada". O próximo ganho de acerto vem do **RF-Q02**, que continua pendente. Também seguem pendentes: RF-Q01 (linha de base em CPU/int8), RF-Q05, RF-Q06, RF-Q08, RF-Q09, RF-C01, RF-C02 (ações do operador), RF-C05, RF-C06 e RF-L06.

## 10. Rodada de qualidade: menos indeterminadas sem sobreajuste (`r3`, `r4`)

Para não ajustar a solução às respostas do benchmark, os 140 casos foram divididos: os pares servem para diagnóstico e ajuste, e os ímpares só para validação. Nenhuma mudança foi desenhada olhando os ímpares.

Causas encontradas nas indeterminadas do conjunto de ajuste:
- **A mais frequente:** o juiz dava o veredito certo, mas a citação literal que ele devolvia era descartada por artefatos de extração do PDF (hifenização na quebra de linha, números de linha de preprint, ligaduras, duas colunas intercaladas, marcadores de referência).
- Contradições com população ou condições só parcialmente comparáveis viravam indeterminadas, mesmo quando era a mesma medida no artigo citado.

Correções, todas gerais e com testes (`test_evidence_alignment.py`):
- `evidence.aligned_evidence` localiza a citação tolerando esse ruído e mantém as garantias:
  - 90% das palavras na ordem;
  - todos os números iguais;
  - pouco texto extra entre as palavras;
  - rejeita frases invertidas ou inventadas.
- `weigh_evidence` mantém "contraditória", marcada para revisão, quando é a mesma medida no artigo citado.

| | `r2` | `r3` | `r4` |
|---|---|---|---|
| Ajuste (70) | 50 | 56 | 56 |
| Validação (70) | 43 | 50 | **52** |
| **Total** | 93 (66,4%) | 106 (75,7%) | **108 (77,1%)** |
| Indeterminadas | 24 | 14 | 12 |
| Fontes inventadas / contradições falsas | 0 / 0 | 0 / 0 | 0 / 0 |

O que ainda separa o resultado de 100%:
- **Recuperação sem citação:** cerca de 7 casos com o artigo errado ou sem atribuição.
- **Ruído do gabarito:**
  - artigos com duas versões na biblioteca (Pagotto 2018 em português e em inglês) contam como "artigo errado";
  - citações geradas fora da ABNT, como "(Filho et al., 2009)" em vez de "(SILVA FILHO, 2009)";
  - casos "sustentada" cujo texto inverte a frase original.

Esses casos devem ser corrigidos no gabarito, não no sistema.

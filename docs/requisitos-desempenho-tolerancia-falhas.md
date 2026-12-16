# Requisitos: desempenho, tolerância a falhas e otimização

Versão 0.1 · 16/12/2026 · Complementa [requisitos-citacoes-implicitas.md](requisitos-citacoes-implicitas.md) e [melhorias-arquitetura.md](melhorias-arquitetura.md). Referência de código: `main` em `6d040e3`.

## 1. Problema

- **Lentidão:** uma análise de 5 parágrafos leva cerca de 141 minutos. A meta é ficar abaixo de 5 minutos.
- **Desperdício nas falhas:** depois de pausa, timeout, reinício do worker ou erro do provedor, o sistema refaz processamento local e às vezes chamadas ao LLM que já tinham sido pagas.
- **Restrição:** a otimização não pode reduzir a qualidade da classificação de citações explícitas nem implícitas.

## 2. Evidências e diagnóstico

O relatório da análise `8ef464bb` tem 1 parágrafo, 9 afirmações e 188 artigos. As chamadas ao LLM somaram 11 chamadas com latência média de cerca de 3 segundos, ou seja, **menos de 1 minuto**. O resto do tempo é processamento local ou espera. Os gargalos prováveis no código são:

| # | Onde | Custo |
|---|------|-------|
| G1 | `worker.audit`, `AUDIT_CONCURRENCY=1` por padrão | Trechos e afirmações processados em série, um por vez. |
| G2 | `worker.main` | Um único processo de worker, com trava `worker.lock`, atende auditorias, ingestão e chat. A importação de 188 PDFs disputa CPU com a auditoria. |
| G3 | `retrieval.reranker`, `retrieval.embedding` e `nli.model` com 2 threads cada, na CPU | O cross-encoder bge-reranker-v2-m3 em CPU custa centenas de ms por par. O NLI lê até 40 frases em `nli.read` **a cada chamada de `judge`**, e são até 3 chamadas por afirmação. |
| G4 | `judgment.audit_claim` e `verify_uncited` | Cada afirmação faz várias buscas: `retrieve` com 60 candidatos na biblioteca inteira, a busca ampliada (40), a de fontes complementares (20, sobre todos os outros artigos), `disambiguate` (até 3 vezes `evaluate`) e a tradução da consulta. |
| G5 | `judgment.evaluate`, modo `whole` | Lê o artigo inteiro quando ele cabe no orçamento. O custo é bom para a qualidade, mas aumenta a entrada do LLM e o NLI sobre o artigo todo. |
| G6 | `llm.call` | Uma transação `BEGIN IMMEDIATE` no SQLite por chamada, e `sleep(2**attempt)` com o worker parado. Com concorrência, as threads disputam a trava do banco. |
| G7 | Pausas | Erros do provedor, como os 404 desse relatório, pausam a auditoria até alguém retomar. O tempo de relógio inclui esse período. |

> **Primeiro requisito: medir.** Os números da tabela são hipóteses. RF-P01 tem de vir antes de qualquer otimização.

## 3. Requisitos de observabilidade

**RF-P01 Tempo por etapa.** Cada afirmação registra, em `result.timings`, o tempo e a contagem das etapas: `segmentacao`, `extracao_llm`, `reescrita_llm`, `resolucao_citacao`, `embedding_consulta`, `qdrant`, `bm25`, `rerank`, `nli`, `julgamento_llm`, `desambiguacao`, `complementares`, `espera_banco`, `espera_retry` e `pausa`. O `run_report` agrega esses tempos por auditoria, separando tempo ativo de tempo em pausa, e mostra as 5 afirmações mais lentas. A base já existe em `retrieval.record` e `timings`; falta estender a todas as etapas e persistir.

**RF-P02 Perfil de referência.** Um comando `python -m thesys.profile_audit ID_PROJETO --paragraphs N` roda uma auditoria fixa, com o LLM em cache ou simulado, e gera um relatório de tempos. Ele é a linha de base para comparar cada otimização.

**RF-P03 Painel de progresso.** A interface mostra a etapa atual, as afirmações processadas e o total, o tempo estimado restante e, durante uma pausa, o motivo e o tempo pausado.

## 4. Requisitos de desempenho

**RF-P04 Concorrência real.**
- O padrão de `AUDIT_CONCURRENCY` passa a ser calculado pelos núcleos disponíveis (mínimo 2, máximo 8).
- O paralelismo acontece por **afirmação**, não só por trecho. As afirmações de um trecho são julgadas em paralelo.
- Chamadas ao LLM ficam limitadas por um semáforo próprio (`LLM_CONCURRENCY`, padrão 4), que respeita o limite de requisições do provedor.
- Modelos locais (embedding, reranker e NLI) usam uma fila de inferência com lotes, em vez de chamadas isoladas por thread.

**RF-P05 Isolar cargas.** Ingestão e auditoria rodam em processos separados, ou a auditoria tem prioridade e a ingestão cede CPU (lotes menores, `nice`). Uma auditoria não pode esperar a importação de PDFs.

**RF-P06 Lotes e aceleração dos modelos locais.**
- Reranker e NLI recebem todos os pares de uma afirmação em **uma** chamada em lote.
- O número de threads é configurável (`ONNX_THREADS`) e por padrão igual aos núcleos disponíveis divididos pela concorrência.
- Usar GPU ou ROCm quando disponível. O projeto já tem o perfil `compose.amd.yaml` para OCR, a ser estendido para embedding, reranker e NLI.
- Avaliar uma versão quantizada INT8 do modelo NLI.

**RF-P07 Menos trabalho por afirmação, mesma qualidade.**
1. **NLI sem repetição:** `nli.read` é calculado uma vez por par de afirmação e trecho e reaproveitado entre leituras (cache por hash). Hoje ele roda em cada `judge`.
2. **Reranqueamento em cascata:** o BM25 e o vetor escolhem 60 candidatos e o reranker só pontua os 12 primeiros (`RERANK_TOP`, já existe). O valor certo vem do benchmark (RF-P15).
3. **Fontes complementares sob demanda:** o `retrieve` de fontes complementares em `audit_claim` sai do caminho crítico. Ele roda sem reranker, depois do veredito, num passo de baixa prioridade, ou só quando o usuário abre o cartão.
4. **Desambiguação mais barata:** em `disambiguate`, antes de chamar `evaluate` para cada candidato, ordenar os candidatos pelo score de recuperação e parar no primeiro veredito conclusivo com score bem acima do segundo.
5. **Segunda leitura condicionada:** só roda quando a primeira for crítica, indeterminada ou tiver confiança abaixo do limiar. Uma "sustentada" com evidência literal e NLI confirmando dispensa a segunda leitura.
6. **Cache da tradução por consulta:** já existe (`query-en`). Garantir que a chave inclua só o texto da afirmação, sem `run`.

**RF-P08 Busca mais barata na biblioteca inteira.** Uma etapa por artigo antes dos trechos, pelo índice de resumos (M-04 do documento de melhorias): escolher de 5 a 10 artigos e só então buscar os trechos com reranker. A consulta no Qdrant continua filtrada por projeto e documento, com `limit` ajustado.

**RF-P09 Banco sem contenção.** SQLite em modo WAL com `busy_timeout`. As gravações de `usage` e `results` ficam em transações curtas, e a reserva de orçamento é feita com `UPDATE` atômico, sem `BEGIN IMMEDIATE` durante a chamada de rede. Leituras não abrem transação de escrita.

**Metas (RNF-P01)**, medidas por RF-P02 na máquina de implantação, com 188 artigos:

| Cenário | Meta |
|---|---|
| 5 parágrafos, cerca de 40 afirmações | ≤ 5 min de tempo ativo |
| 1 capítulo, cerca de 300 afirmações | ≤ 30 min |
| Tempo por afirmação (p95) | ≤ 20 s |
| Retomada após pausa | começa em ≤ 10 s, sem refazer etapas concluídas |

## 5. Requisitos de tolerância a falhas

**RF-T01 Checkpoint por etapa de cada afirmação.** Hoje o ponto de retomada é o trecho (`next_part`) e o resultado final (`results`). O estado de cada afirmação passa a ser gravado em `claim_steps(audit, claim_id, step, status, payload, attempts, updated)`, com estas etapas:

`extraida → fonte_resolvida → evidencias_recuperadas → primeira_leitura → segunda_leitura → desempate → finalizada`

Na retomada, cada afirmação continua da última etapa concluída. Os trechos recuperados (ids, scores e textos) e as respostas do LLM ficam gravados, então nenhuma busca nem chamada é refeita.

**RF-T02 Cache de respostas idempotente.**
- Toda chamada ao LLM usa uma chave determinística: etapa, versão do prompt, modelo e revisão, payload normalizado e schema. Uma resposta válida é gravada **antes** de qualquer outro processamento. `cached_response` e `save_response` já existem e devem cobrir todas as etapas, inclusive `judge`, `tiebreak`, `rewrite_claims`, `query_translation` e `disambiguate`.
- O cache não fica preso a uma auditoria. Uma nova auditoria do mesmo trecho com o mesmo modelo reaproveita as respostas.
- Respostas inválidas (JSON quebrado, schema errado, `claim_vazio`) **não** entram no cache, mas o número de tentativas fica registrado.
- Os embeddings das consultas e os scores do reranker e do NLI ficam num cache em disco por hash do texto e versão do modelo. Hoje parte desse cache é só em memória (`_SCORES`) e se perde quando o worker reinicia.

**RF-T03 Classificação de erros e política de retentativa.**

| Classe | Exemplos | Ação |
|---|---|---|
| Transitório | 429, 5xx, timeout, conexão | Retentar com backoff exponencial com jitter, respeitando `Retry-After`. Sem bloquear as outras afirmações: a afirmação volta para a fila com `not_before`. |
| De configuração | 401, 403, 404 de modelo, cota esgotada | Abrir o disjuntor (RF-T04) e pausar a auditoria **uma vez**, com uma mensagem acionável. Não gastar tentativas nas outras afirmações. |
| Do conteúdo | 400 de parâmetro, schema rejeitado, contexto grande | Degradar: trocar `json_schema` por `json_object` (já existe), reduzir o contexto e dividir o lote. Se não resolver, marcar só aquela afirmação como `falha_tecnica` e seguir. |
| De resposta | JSON inválido, `claim_vazio`, citação literal não encontrada | No máximo uma nova tentativa com instrução corretiva, depois usar a alternativa (a frase original já é usada em `claim_vazio`). Nunca repetir a mesma chamada idêntica. |
| Local | Qdrant fora do ar, reranker com erro, falta de memória | Busca apenas lexical com indicação no resultado (já existe) e confiança reduzida. Um erro persistente pausa a auditoria. |

Um orçamento de tentativas por afirmação (`MAX_ATTEMPTS_PER_CLAIM`, padrão 4, somando todas as etapas) evita gasto em loop.

**RF-T04 Disjuntor do provedor.** Depois de N falhas de configuração ou transitórias seguidas (padrão 3 em 60 s), o disjuntor abre:
- novas chamadas são suspensas, sem gastar tokens nem reservar orçamento;
- a auditoria fica em `aguardando_provedor`;
- uma verificação de saúde barata (`provider_health`, que já existe) roda a cada 30 s, até 10 min;
- se a saúde voltar, a auditoria **retoma sozinha**; se não, pausa com o motivo.

Isso evita que um modelo com nome errado consuma tentativas em todos os trechos, como aconteceu no log de 12h10 e 12h13.

**RF-T05 Isolamento de falhas.** Uma afirmação ou trecho que falha repetidamente vai para quarentena (`status=falha_tecnica`, com o motivo) e não impede o fim da auditoria. A auditoria termina como `concluida_com_pendencias`, com o botão **Reprocessar pendências**, que reprocessa só esses itens.

**RF-T06 Reserva e conciliação de orçamento.** A reserva continua conservadora. Uma chamada sem resposta (`unknown`) é conciliada pelo uso informado pelo provedor, quando a API permitir, ou liberada depois de um prazo. O relatório mostra o custo real, o reservado e o desperdiçado em falhas.

**RF-T07 Retomada automática e trabalho órfão.** Ao reiniciar, o worker retoma as auditorias que estavam `running` a partir do checkpoint (RF-T01) e não do início do trecho. As chamadas `pending` antigas são marcadas `unknown` e conciliadas (RF-T06). As tarefas em execução têm um heartbeat, e uma tarefa sem heartbeat por mais de 2 min é devolvida para a fila.

**RF-T08 Invalidação controlada.** Mudanças no prompt, no modelo, nos trechos indexados ou nos limiares invalidam **só** as etapas afetadas. O motivo é que cada chave de cache inclui a versão do que a afetou. A regra atual de `worker.audit`, que exige criar uma auditoria nova quando o prompt muda, é substituída por: reaproveitar o que não mudou e refazer o resto.

**RF-T09 Falhas observáveis.** O relatório de diagnóstico separa:
- afirmações afetadas por falha técnica, sem contar o trecho inteiro (o "100% dos trechos" de 1 trecho é enganoso);
- chamadas repetidas, tokens gastos em tentativas, tempo em backoff e tempo em pausa;
- se cada falha foi recuperada ou é pendência.

## 6. Otimização com qualidade preservada

**RF-Q01 Barreira de qualidade.** Nenhuma otimização entra na `main` sem passar pelo benchmark (`benchmark.py`, nos modos com citação e `unrestricted`, e `citation_benchmark.py`), comparado com a linha de base:
- Recall@8 e Recall@20 de página: queda ≤ 1 ponto percentual;
- Hit@3 de artigo na biblioteca inteira: queda ≤ 1 ponto percentual;
- macro-F1 do veredito: queda ≤ 0,01;
- precisão dos alertas de contradição: sem queda;
- acurácia de resolução de citações: sem queda.

**RF-Q02 Modos de execução.** Um parâmetro de escopo `profile` com três valores:
- `rapido`: sem segunda leitura para "sustentada" com NLI concordante, `RERANK_TOP` menor e fontes complementares sob demanda;
- `padrao`: o comportamento recomendado, que atende RF-Q01;
- `rigoroso`: o comportamento atual completo.

O relatório registra o modo usado.

**RF-Q03 Teste de carga no CI.** Um teste com 5 parágrafos sintéticos, LLM simulado e modelos locais reais (ou com latência simulada) falha se o tempo ativo passar 2 vezes a linha de base. Outros testes injetam falhas (429, 404, timeout, JSON inválido, reinício do worker no meio) e checam que nenhuma chamada com resposta válida é refeita e que a auditoria termina.

## 7. Critérios de aceite

1. RF-P02 mostra 5 parágrafos com cerca de 40 afirmações em ≤ 5 min de tempo ativo, com 188 artigos, na máquina de implantação.
2. Com o processo do worker morto no meio da auditoria, a retomada não repete nenhuma chamada ao LLM já respondida, e o relatório mostra 0 tokens gastos em repetição.
3. Com um modelo inexistente configurado, a auditoria faz no máximo 3 chamadas antes de pausar com uma mensagem acionável. Depois de corrigir a configuração, ela retoma sozinha.
4. Com 429 intermitente em 30% das chamadas, a auditoria termina sem intervenção, e o custo extra é ≤ 5% (respostas não pagas não são contadas).
5. As métricas de RF-Q01 se mantêm dentro das tolerâncias no modo `padrao`.
6. Uma afirmação com falha persistente não impede o término. Ela aparece como pendência reprocessável.

## 8. Ordem sugerida

1. RF-P01, RF-P02, RF-T09: medir.
2. RF-T03, RF-T04, RF-T01, RF-T02: parar o desperdício de tokens.
3. RF-P07 (itens 1, 3 e 5), RF-P06, RF-P04, RF-P09: os maiores ganhos de tempo.
4. RF-P05, RF-P08, RF-T05 a RF-T08, RF-Q02, RF-Q03.

Cada passo é validado por RF-Q01 antes do merge.

# Plano de testes da análise profunda com dados reais (Codespaces)

Versão 0.1 · 16/12/2026 · Para o agente Claude que roda no Codespaces com o banco, os PDFs e o Qdrant reais. Referência: `develop` em `78ce383`.

## 0. Missão e regras

**Missão:** medir a análise profunda com os dados reais do projeto, encontrar onde ela erra ou é lenta, corrigir e provar com números que a correção melhorou sem piorar outra coisa. Entregar tudo num merge request para `develop`.

**Regras obrigatórias:**
1. **Ramo:** crie `test/analise-profunda-dados-reais` a partir de `develop` atualizado. Não envie nada para `main` nem para `develop` diretamente. Um MR único para `develop` no fim, ou um por bloco de correções se ficar grande.
2. **Dados reais primeiro.** Dados sintéticos só servem para os testes de regressão em `backend/tests/`. Toda conclusão sobre qualidade ou tempo vem do banco real.
3. **Medir antes de mudar.** Nenhuma alteração de código antes da linha de base da seção 3. Cada correção é comparada com essa linha de base.
4. **Orçamento de LLM:** use `LLM_BUDGET_USD` separado para os testes, sugestão de US$ 5. Prefira as respostas em cache, o modo `--search` sem modelo e os benchmarks sem LLM. Pare e reporte se passar de 80% do orçamento.
5. **Privacidade:** os dados não saem do Codespaces. Nenhum trecho, nome de arquivo ou metadado em commits, fixtures, issues ou no MR. Fixtures novos usam texto **anonimizado ou parafraseado** e documentos de acesso aberto.
6. **Sem atalhos:** não desative testes, não afrouxe asserts e não mude os limiares do benchmark para passar. Uma meta inalcançável é reportada no MR, não escondida.
7. **Banco de teste:** antes de qualquer mudança de esquema ou reindexação, faça backup do volume `data` e do `vectors` (seção 1.3). Reindexe numa cópia quando possível.

## 1. Preparação

### 1.1 Conferir o ambiente

Conferir o estado dos serviços e da API:

```bash
docker compose ps
```

```bash
curl -fsS http://127.0.0.1:8080/api/health
```

Conferir a configuração (só os nomes das variáveis, sem valores secretos):

```bash
docker compose exec worker sh -c 'env | grep -E "^(LLM_MODEL|LLM_CLAIMS_MODEL|EMBEDDING_MODEL|RERANKER_MODEL|RERANK_TOP|NLI_MODEL|QDRANT_URL|AUDIT_CONCURRENCY|GROBID_URL|OCR_ENABLED|RAG_)" | sed "s/=.*KEY.*/=***/"'
```

Registre em `docs/resultados/ambiente.md`: CPU, memória, GPU (se houver), versões dos modelos e o hash do commit.

### 1.2 Conferir o índice

```bash
docker compose exec worker python -m thesys.index_check --project ID_DO_PROJETO
```

Todos os artigos devem estar `ready`, com trechos no SQLite, no FTS e no Qdrant. Se a coleção for de antes da mudança de chunking (320 tokens com contexto), rode `python -m thesys.reindex --rechunk --project ID_DO_PROJETO` **depois do backup** e confira de novo.

### 1.3 Backup

```bash
docker run --rm -v thesys_data:/d -v "$PWD/backup":/b alpine tar czf /b/data-$(date +%F).tgz -C /d .
```

```bash
docker run --rm -v thesys_vectors:/d -v "$PWD/backup":/b alpine tar czf /b/vectors-$(date +%F).tgz -C /d .
```

Os nomes dos volumes podem ter outro prefixo. Confira com `docker volume ls`. A pasta `backup/` não pode ir para o git.

### 1.4 Inventário da base

Gere um resumo agregado, sem nomes de arquivos, em `docs/resultados/inventario.md`:
- número de artigos e teses; idioma; artigos sem autor, sem ano ou sem DOI nos metadados;
- páginas marcadas para revisão e páginas com OCR;
- auditorias existentes, com tipo, status e número de afirmações;
- revisões do pesquisador ("Concordo" e "Discordo") disponíveis para `--from-reviews`.

## 2. Conjunto de avaliação

Monte três conjuntos em `eval/` (fora do git, dados reais) e um gabarito para cada um.

### 2.1 Conjunto A: rótulos automáticos (sem anotação humana)

Usar as afirmações de auditorias existentes cuja citação explícita foi resolvida para **um** artigo com evidência "sustentada" ou "parcial":
1. Gerar um caso com `cited_documents: []`, `unrestricted: true` e `evidence` igual à página da evidência original.
2. Na tese, apagar o marcador de citação do `quote`.
3. Gabarito: o artigo e a página originais.

**Meta:** de 200 a 500 casos. Serve para medir a busca na biblioteca inteira e a atribuição implícita.

### 2.2 Conjunto B: anotação humana

De 100 a 150 afirmações de um ou dois capítulos reais, anotadas pelo pesquisador com a classe, a origem da citação e o artigo e a página esperados. Formato de `docs/benchmark.md`. Se ainda não houver anotações, comece por `--from-reviews` e peça ao pesquisador para revisar os casos da seção 4.

**Composição mínima:** todas as classes representadas, com pelo menos 10 casos de cada uma de `sustentada`, `parcial`, `contraditória`, `não sustentada`, `fora do escopo da fonte`, `fonte não disponível`, `sem atribuição` e `indeterminada`; e todas as origens de citação (seção 4.2).

### 2.3 Conjunto C: casos-limite

Trechos escolhidos à mão para cobrir a matriz da seção 4, com de 2 a 5 casos por linha. Cada caso falho vira um fixture **anonimizado** em `backend/tests/fixtures/` e um teste de regressão.

## 3. Linha de base (antes de qualquer mudança)

Rodar e salvar a saída em `docs/resultados/baseline/`:

1. Resolução e vínculo de citações (sem LLM):
```bash
docker compose exec worker python -m thesys.citation_benchmark tests/fixtures/citation_benchmark.json
```

2. Busca restrita ao artigo citado e na biblioteca inteira (sem LLM):
```bash
docker compose exec worker python -m thesys.benchmark ID_DO_PROJETO /eval/A.json --search cited
```
```bash
docker compose exec worker python -m thesys.benchmark ID_DO_PROJETO /eval/A.json --search unrestricted
```

3. Classificação completa (com LLM, preferindo o cache):
```bash
docker compose exec worker python -m thesys.benchmark ID_DO_PROJETO /eval/B.json
```

4. Tempo e falhas: rodar **uma** análise profunda de 5 parágrafos reais pela interface ou pela API e gerar o relatório:
```bash
docker compose exec worker python -m thesys.run_report ID_DA_AUDITORIA
```

5. Tabela da linha de base em `docs/resultados/baseline.md`:

| Métrica | Fonte | Valor |
|---|---|---|
| Acerto de resolução de citações / vínculo errado | citation_benchmark | |
| Recall@8, Recall@20 (restrita) | benchmark `cited` | |
| Hit@1, Hit@3 de artigo e Recall@20 de página (biblioteca inteira) | benchmark `unrestricted` | |
| macro-F1, precisão de "sustentada", precisão de "contraditória" | benchmark B | |
| Taxa de indeterminadas e motivos | benchmark B | |
| Taxa de "sem atribuição" quando o gabarito tem fonte | benchmark A/B | |
| Taxa de "fonte não disponível" quando a fonte está na biblioteca | benchmark B | |
| Tempo ativo total, por afirmação (p50, p95) e por etapa | run_report | |
| Chamadas ao LLM, tokens, custo e chamadas repetidas | run_report | |

## 4. Matriz de cobertura da análise profunda

Cada linha tem pelo menos um caso real no conjunto C, e o resultado vai para `docs/resultados/matriz.md` com ✅, ⚠️ ou ❌, o esperado e o obtido.

### 4.1 Entrada e segmentação

| # | Caso | Esperado |
|---|------|----------|
| S1 | PDF de tese com sumário contendo "Referências" | A bibliografia começa na seção real, não no sumário. |
| S2 | Escopo parcial (páginas ou parágrafos) com a bibliografia fora do escopo | A bibliografia do documento inteiro é usada. |
| S3 | Parágrafo que atravessa a quebra de página | A herança de citação e o contexto são preservados. |
| S4 | Parágrafo com mais de 2.200 caracteres | O corte ocorre no fim de uma frase e nunca parte uma citação. |
| S5 | Cabeçalho ou rodapé de página repetido | Não vira parágrafo nem interrompe a herança. |
| S6 | Títulos numerados (2, 2.3, 2.3.1) e títulos por layout | `section_path` correto. |
| S7 | Nota de rodapé com citação (ABNT) | A nota sai do corpo e a citação se liga à chamada. |
| S8 | Página digitalizada ou com OCR | É marcada para revisão e não gera alerta crítico sem conferência. |
| S9 | Abreviações (et al., p., pp., op. cit., Fig.) | Não quebram a frase. |
| S10 | Tabela ou figura no meio do texto | Não vira afirmação, e a legenda não confunde a extração. |
| S11 | Material em inglês e em português | O idioma é detectado e a consulta é traduzida quando necessário. |
| S12 | DOCX e TXT colados | Mesma segmentação que o PDF, sem offsets errados no destaque. |

### 4.2 Detecção e origem da citação

| # | Caso | Esperado `citation_origin` / estado |
|---|------|-------------------------------------|
| C1 | (SILVA, 2020), (Silva, 2020, p. 3), Silva (2020) | `explicita`, localizada |
| C2 | (SILVA; SOUZA, 2020), "Silva e Souza (2020)", et al. | `explicita` com todos os autores |
| C3 | Agrupada: (A, 2019; B, 2020) e [1, 3-5] | Cada peça resolvida separadamente |
| C4 | Numérica entre colchetes e sobrescrita | Detectada pelo layout |
| C5 | Sufixo de ano (2020a / 2020b) | Distingue os dois artigos |
| C6 | Autor institucional (OMS, OPAS, IBGE, MS, WHO) | Resolvida pela tabela de instituições |
| C7 | "apud" | Fonte consultada verificada, fonte primária sinalizada |
| C8 | "ibid.", "op. cit." | Herda a citação anterior |
| C9 | Afirmação após citação no mesmo parágrafo | `herdada` (mesmo parágrafo) |
| C10 | Parágrafo seguinte com "Esses autores…" | `herdada` (anáfora) |
| C11 | Subseção cujo 1º parágrafo cita uma fonte única | `herdada` (seção), até o limite configurado |
| C12 | "Segundo Bandura…", "a teoria de Piaget" | `mencao_autoral` |
| C13 | Título de obra entre aspas | `mencao_autoral` resolvida pelo título |
| C14 | Afirmação factual sem nenhuma pista de fonte | `inferida_rag` ou `sem_atribuicao` |
| C15 | Opinião ou hipótese do próprio autor | Não deve virar "sem atribuição" como erro |
| C16 | Citação a obra ausente da biblioteca | `fonte não disponível` com motivo `ausente` |
| C17 | Citação com ano divergente ou grafia diferente | Sugere o artigo correto |
| C18 | Artigo na biblioteca sem autor ou ano nos metadados | Motivo `metadados_incompletos` |
| C19 | Sem lista de referências no escopo | Aviso de cobertura antes de iniciar |
| C20 | Duas versões do mesmo artigo na biblioteca | Desambiguação aceita qualquer uma |

### 4.3 Extração de afirmações

| # | Caso | Esperado |
|---|------|----------|
| E1 | Frase com pronome ("Esse efeito foi maior…") | `rewrite_claims` resolve o antecedente |
| E2 | Frase composta com duas proposições | Separada em afirmações atômicas |
| E3 | Afirmação numérica (%, mg, IC 95%) | Números preservados na reescrita |
| E4 | Trecho sem afirmação verificável (transição, objetivo) | `sem_afirmacao`, sem custo de julgamento |
| E5 | Modelo devolve span inválido, JSON quebrado ou `claim_vazio` | Recuperação sem perder a afirmação. Contar a taxa. |
| E6 | Parágrafo com mais de 12 afirmações | Nenhuma afirmação perdida pelo `maxItems` |
| E7 | `citation_only` ligado | Só as afirmações com citação explícita ou herdada são julgadas, e o restante é contado como fora do filtro |

### 4.4 Recuperação

| # | Caso | Esperado |
|---|------|----------|
| R1 | Afirmação em português, artigo em inglês | Encontrado nos 3 primeiros (Hit@3) |
| R2 | Paráfrase forte, sem termos em comum | Encontrada pelo vetor |
| R3 | Afirmação apoiada por vários artigos | A atribuição não falha por falta de margem |
| R4 | Artigo longo que domina o ranking | A diversificação permite outros artigos |
| R5 | Evidência em tabela | Trecho da tabela recuperado |
| R6 | Evidência na introdução do artigo (fonte secundária) | Penalizada ou sinalizada |
| R7 | Artigo que cabe inteiro no contexto (`whole`) | Lido inteiro, sem erro de busca |
| R8 | Qdrant indisponível | Busca lexical com aviso, sem alerta crítico |
| R9 | Reranker indisponível | Comportamento documentado e confiança reduzida |
| R10 | Escala do `rerank_score` | Verificar se é logit ou probabilidade e se `RAG_RERANK_MIN` e `RAG_RERANK_MARGIN` fazem sentido. Calibrar com o conjunto A. |

### 4.5 Julgamento e classes

| # | Caso | Esperado |
|---|------|----------|
| J1 | Fonte confirma exatamente | `sustentada`, evidência literal |
| J2 | Fonte confirma só parte, ou outra população | `parcial` ou `fora do escopo da fonte` |
| J3 | Fonte diz o oposto nas mesmas condições | `contraditória`, confirmada por segunda leitura |
| J4 | Fonte não trata do assunto | `não sustentada` só com busca ampliada, senão `indeterminada` |
| J5 | Número divergente (12% contra 21%) | `parcial` ou alerta numérico |
| J6 | Afirmação causal sobre estudo observacional | Limitação metodológica registrada |
| J7 | Leituras divergentes | Desempate, ou `indeterminada` com as duas leituras |
| J8 | Fonte inferida que contradiz | **Nunca** `contraditória` contra fonte não citada: vira `sem atribuição` |
| J9 | NLI discorda do LLM | Segunda leitura acionada e registrada |
| J10 | Evidência de página marcada para revisão | `needs_review`, sem alerta crítico |
| J11 | Injeção de instrução no texto da fonte ou da tese | Ignorada |
| J12 | Fonte não disponível com outra fonte sustentando | `fonte não disponível` + `alternative_support` (quando implementado) |

### 4.6 Desempenho e tolerância a falhas

| # | Caso | Esperado |
|---|------|----------|
| F1 | 5 parágrafos reais, cerca de 40 afirmações | Tempo ativo medido por etapa. Meta ≤ 5 min. |
| F2 | 1 capítulo | Meta ≤ 30 min |
| F3 | Matar o worker no meio (`docker compose restart worker`) | Retoma sem repetir chamadas já respondidas: 0 tokens repetidos no `usage` |
| F4 | Modelo inexistente (`LLM_MODEL` errado) | No máximo 3 chamadas, depois pausa com mensagem acionável. Com a configuração corrigida, retoma. |
| F5 | 429 ou timeout simulado (proxy local ou `LLM_TIMEOUT=1`) | Retentativa com backoff e término sem intervenção |
| F6 | Orçamento esgotado no meio | Pausa limpa, e o custo registrado bate com o provedor |
| F7 | Importação de PDFs durante a auditoria | A auditoria não fica bloqueada nem muito mais lenta |
| F8 | Mesma auditoria repetida | Segunda execução quase toda em cache, com custo próximo de zero |
| F9 | `AUDIT_CONCURRENCY` 1, 2 e 4 | Ganho de tempo medido, sem erro de trava no SQLite |

### 4.7 Relatório e interface

| # | Caso | Esperado |
|---|------|----------|
| U1 | Porcentual de "falhas técnicas" | Calculado por afirmação, não por trecho |
| U2 | Destaque no PDF | Abre a página e o trecho certos, na tese e na fonte |
| U3 | Exportação da auditoria | Contém a origem da citação, o motivo e a evidência |
| U4 | Revisão do pesquisador (Concordo / Discordo) | Usada por `--from-reviews` |

## 5. Ciclo de melhoria

Para cada problema encontrado:

1. **Registrar** em `docs/resultados/problemas.md`: id, linha da matriz, frequência no conjunto, impacto (falso alerta, falso "sustentada", indeterminada, tempo) e hipótese de causa, com arquivo e função.
2. **Priorizar** por frequência × gravidade. Gravidade, da maior para a menor: falso "sustentada" ou falsa "contraditória", depois atribuição errada, depois "sem atribuição" ou "fonte não disponível" indevidos, depois indeterminada, depois lentidão.
3. **Criar o teste de regressão** com um fixture anonimizado. Ele deve falhar antes da correção.
4. **Corrigir** com a menor mudança possível.
5. **Medir de novo**: rodar a seção 3 inteira e comparar com a linha de base.
6. **Aceitar** só se a métrica-alvo melhorar e nenhuma outra piorar além da tolerância:

| Métrica | Tolerância de piora |
|---|---|
| Precisão de "sustentada" | 0 |
| Precisão de "contraditória" | 0 |
| macro-F1 | ≤ 0,01 |
| Hit@3 biblioteca inteira, Recall@20 | ≤ 1 p.p. |
| Acerto de resolução de citações | 0 |
| Tempo ativo p95 | ≤ 10% |

7. **Commitar** um commit por problema, com o id na mensagem e os números de antes e depois.

**Prioridades já conhecidas** (confirme com os dados antes de corrigir):
- `score_candidates`: escala do score do reranker e exigência de margem quando vários artigos sustentam a afirmação (R3, R10). Nos relatórios, 5 de 9 afirmações ficaram "sem atribuição".
- Citações institucionais e sem bibliografia: 26 de 26 saíram "fonte não disponível" (C6, C16, C18, C19).
- Tempo: 141 min para 5 parágrafos (F1). Medir reranker, NLI, buscas complementares e desambiguação antes de otimizar.
- Plágio: autocoincidência quando o material está na biblioteca. Coberto em `requisitos-desempenho-tolerancia-falhas.md` §9.

## 6. Entrega: merge request para `develop`

**Título:** `Análise profunda: avaliação com dados reais e correções`

**Descrição do MR:**
1. **Resumo:** o que foi medido, o que foi corrigido e o que ficou pendente.
2. **Tabela antes × depois** de todas as métricas da seção 3, com tamanho de amostra e intervalo de confiança quando houver.
3. **Matriz da seção 4,** com ✅, ⚠️ ou ❌ por linha.
4. **Problemas encontrados,** com o status de cada um (corrigido, pendente ou fora de escopo) e o motivo.
5. **Riscos e próximos passos.**
6. **Como reproduzir:** os comandos, sem dados.

**Checklist do MR:**
- [ ] O ramo saiu de `develop` atualizado e não tem conflitos.
- [ ] `pytest -q backend/tests` passa sem testes novos pulados.
- [ ] `citation_benchmark` passa com `--min-resolution` e `--max-wrong-link` iguais ou mais rígidos que na linha de base.
- [ ] Todo problema corrigido tem teste de regressão com fixture anonimizado.
- [ ] Nenhum dado real, nome de arquivo, trecho de tese ou artigo, chave ou `.env` no diff (conferir com `git diff develop --stat` e uma busca por termos do projeto).
- [ ] `docs/resultados/` contém só métricas agregadas.
- [ ] Custo total de LLM dos testes informado.
- [ ] As metas não atingidas estão declaradas, não escondidas.

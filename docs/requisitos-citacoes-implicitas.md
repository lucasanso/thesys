# Requisitos: verificação de afirmações sem citação explícita

Versão 0.1 · 16/12/2026 · Complementa a [especificação v1.2](requisitos_orientador_academico_v1_2.docx) e o [escopo](escopo.md).

## 1. Problema

Em teses de doutorado, muitas afirmações não levam marcador bibliográfico explícito. A fonte é herdada de uma citação anterior do parágrafo ou da seção, aparece apenas como menção ao autor ("segundo o modelo de Bandura"), está implícita no referencial teórico ou é conhecimento atribuível a artigos da biblioteca. Hoje o Thesys não classifica esses trechos, mesmo com o RAG disponível.

## 2. Diagnóstico no código atual

| # | Onde | Comportamento | Efeito |
|---|------|---------------|--------|
| D1 | `judgment.py` · `audit_claim` | Sem `citation`, devolve `indeterminada` com "Nenhuma citação identificada neste trecho." antes de qualquer busca. | A auditoria de citações nunca consulta o RAG para trechos sem marcador. |
| D2 | `extraction.py` · `draft_claims` e `worker.py` · `process_part` | Com `scope.citation_only`, partes sem marcador são descartadas ou marcadas `sem_citacao`. | O trecho fica "fora do filtro" e não entra nas métricas. |
| D3 | `deep_analysis.py` · `analyze_claim` | `sem_citacao` é pulado. Para os demais, sem citação, a busca é feita em todo o corpus. | A busca existe, mas a ponderação seguinte descarta a maior parte dos resultados (D4). |
| D4 | `deep_analysis.py` · `weigh_evidence` | Com `cited=False`, um veredito `não sustentada` vira `indeterminada`, e um `scope_match` `parcial` ou `incerto` também cai em `indeterminada`. Só `direto` sobrevive. | Quase todo trecho sem citação termina indeterminado. |
| D5 | `citations.py` · `nearby_citation` | Procura marcadores só no mesmo parágrafo, até 400 caracteres depois e 250 antes. | Uma citação que vale para o parágrafo anterior ou para a subseção não é herdada. |
| D6 | `citations.py` · `citation_markers` e `grounded_citation` | Reconhecem apenas padrões autor-ano, numéricos, DOI e narrativos com ano. | "Conforme Vygotsky", "a teoria de Piaget" e "esses autores" não são reconhecidos. |
| D7 | `audit.py` · `metrics` | `indeterminada` sai do denominador do IFF. | A tese parece ter boa fidelidade porque as afirmações sem citação não contam. |

## 3. Objetivo

Classificar cada afirmação verificável de um trecho da tese, com ou sem citação explícita. Atribuir a ela uma fonte provável, explicar como a fonte foi inferida e manter separadas as categorias *fonte citada* e *fonte inferida*, para que o orientador nunca confunda as duas.

## 4. Glossário

- **Citação explícita:** marcador literal no trecho (autor-ano, numérico, DOI ou narrativo).
- **Citação herdada:** marcador explícito em outro ponto do parágrafo, do parágrafo anterior ou do início da subseção, que cobre o trecho por contexto.
- **Menção autoral:** nome de autor, teoria ou obra sem ano nem número.
- **Fonte inferida:** documento da biblioteca encontrado pelo RAG, sem vínculo textual com o trecho.
- **Afirmação sem atribuição:** afirmação factual para a qual nenhuma das categorias acima produz fonte.

## 5. Requisitos funcionais

### RF-01 Classificação da origem da citação
Toda afirmação extraída recebe `citation_origin` com um destes valores: `explicita`, `herdada`, `mencao_autoral`, `inferida_rag`, `sem_atribuicao`. O campo aparece no relatório, no PDF anotado, na exportação de auditoria e nos filtros da interface.

### RF-02 Herança de citação por contexto
O sistema propaga uma citação explícita para as afirmações seguintes quando:
1. estão no mesmo parágrafo, sem outro marcador entre elas;
2. estão no parágrafo seguinte e começam com um conector anafórico ("Esses autores", "Os mesmos", "Ainda segundo", "Além disso, o estudo", "They also", "The authors");
3. estão na mesma subseção, cujo primeiro parágrafo cita uma única fonte, com um limite configurável de parágrafos (padrão: 3).

O resultado registra o marcador herdado, a localização de origem e a regra aplicada (`mesmo_paragrafo`, `anafora`, `secao`). Substitui a janela fixa de `nearby_citation` (D5).

### RF-03 Resolução de menção autoral
O sistema reconhece sobrenomes, nomes de teorias epônimas e títulos de obras sem ano. Em seguida, os resolve contra os autores e títulos da bibliografia da tese e dos metadados da biblioteca. Uma correspondência única vira `mencao_autoral` com a fonte resolvida. Várias correspondências viram `ambígua` e entram na conferência de referências, como já ocorre hoje.

### RF-04 Atribuição de fonte por RAG
Quando RF-02 e RF-03 não encontram fonte, o sistema busca no corpus inteiro, com o mesmo `retrieve` híbrido e reranker. Uma fonte só é atribuída quando:
- o melhor trecho supera um limiar de similaridade calibrado (RNF-04);
- a margem para o segundo documento supera um limiar mínimo, ou os dois primeiros trechos estão no mesmo documento;
- o modelo de comparação devolve `scope_match` `direto` ou `parcial`.

Atendidas as condições, a afirmação recebe `inferida_rag` e até três documentos candidatos, ordenados.

### RF-05 Julgamento de afirmações com fonte não explícita
1. `audit_claim` não encerra a análise quando falta citação (D1). A afirmação segue o fluxo RF-02, RF-03 e RF-04 e depois o mesmo julgamento em duas leituras com `reconcile`.
2. `weigh_evidence` recebe `citation_origin` no lugar do booleano `cited`:
   - `explicita`, `herdada` e `mencao_autoral` resolvidas: mesmas regras da citação explícita atual;
   - `inferida_rag` com `scope_match` `direto`: mantém o veredito;
   - `inferida_rag` com `parcial`: mantém `sustentada` ou `parcial` como `parcial`, com `needs_review`;
   - `inferida_rag` com `não sustentada` ou `contraditória`: vira `sem_atribuicao` com sinal de alerta, nunca uma acusação de falta de fidelidade a uma fonte que a tese não citou.
3. Uma afirmação `sem_atribuicao` gera a recomendação "Afirmação factual sem fonte. Considere citar:" e a lista de candidatos da biblioteca, quando houver.

### RF-06 Novo veredito para ausência de atribuição
Adicionar a classe `sem atribuição` em `evidence.CLASSES`, separada de `indeterminada`. Ela indica que a afirmação foi analisada e que falta a citação, não que o sistema falhou. A interface usa uma cor própria e um texto de ação.

### RF-07 Modo "somente citações"
Manter `scope.citation_only`, que passa a usar a origem da citação. O filtro aceita os valores de RF-01, e o padrão de uma nova auditoria inclui `explicita` e `herdada`. Os trechos que o filtro deixa de fora continuam contados como "fora do filtro", com o total exibido (D2).

### RF-08 Métricas separadas
`metrics` passa a devolver:
- IFF por origem: `explicita`, `herdada + mencao_autoral` e `inferida_rag`;
- **taxa de atribuição:** afirmações com fonte, de qualquer origem, sobre o total de afirmações verificáveis;
- contagem de `sem atribuição`.

O IFF principal continua calculado só sobre citações explícitas e herdadas, para comparação com auditorias anteriores (D7).

### RF-09 Transparência na interface
O cartão de cada afirmação mostra a origem com um selo ("Citação herdada de p. 42", "Fonte inferida pela busca"), o trecho de origem e a pontuação de recuperação. O pesquisador pode confirmar, trocar ou rejeitar a fonte inferida. A escolha é salva em `citation_choices` e reaproveitada nas auditorias seguintes.

### RF-10 Extração de afirmações sem marcador
O prompt de `draft_claims` passa a pedir também afirmações factuais sem marcador e devolve em `citation` uma string vazia. O pré-filtro `candidate` deixa de depender de `grounded_citation` quando o modo não é `citation_only`.

## 6. Requisitos não funcionais

- **RNF-01 Custo:** a busca RAG sem citação usa no máximo uma chamada extra ao LLM por afirmação na primeira leitura. A segunda leitura só acontece para `contraditória` ou para margem baixa. O orçamento em `LLM_BUDGET_USD` continua valendo.
- **RNF-02 Desempenho:** em uma tese de 200 páginas, o tempo de auditoria cresce no máximo 40% em relação à versão atual na máquina de implantação.
- **RNF-03 Reprodutibilidade:** herança e resolução autoral são determinísticas e não usam o LLM. Respostas do modelo continuam em cache com nova versão de prompt (`anchor-pairs-2`, `deep-analysis-2`).
- **RNF-04 Calibração:** os limiares de RF-04 são definidos com `calibration.py` sobre o conjunto anotado e versionados com o benchmark.
- **RNF-05 Compatibilidade:** auditorias anteriores sem `citation_origin` são lidas como `explicita` quando têm `citation` e como `sem_atribuicao` quando não têm.
- **RNF-06 Privacidade:** nenhuma mudança no envio de dados. Trechos só vão ao provedor com o consentimento do projeto.

## 7. Critérios de aceite

1. **Conjunto de teste:** pelo menos 100 afirmações sem citação explícita, anotadas por especialistas em teses reais, com origem e fonte esperadas, adicionadas ao `benchmark.py`.
2. **Atribuição:** acurácia ≥ 90% para `herdada`, ≥ 85% para `mencao_autoral` e Recall@3 ≥ 80% da fonte correta para `inferida_rag`.
3. **Indeterminação:** a proporção de afirmações sem citação explícita classificadas como `indeterminada` cai de quase 100% para ≤ 25%.
4. **Segurança dos alertas:** nenhum alerta de `contraditória` ou `não sustentada` sobre fonte `inferida_rag` sem evidência literal, e precisão ≥ 95% nos alertas sobre fontes herdadas.
5. **Regressão:** as métricas atuais de citações explícitas (Recall@20 95%, macro-F1 0,85) não pioram.
6. **Testes automatizados:** novos casos em `tests/test_regressions.py` e `tests/test_indeterminacy.py` cobrem cada regra de RF-02, a resolução de RF-03, os limiares de RF-04 e a matriz de RF-05.

## 8. Fora de escopo

- Detecção de plágio ou de paráfrase sem fonte (`literal_overlap` continua responsável pela sobreposição literal).
- Busca de fontes fora da biblioteca do projeto (Crossref ou web).
- Julgamento de coerência interna entre capítulos.

## 9. Entregas sugeridas

1. **Fase 1, determinística:** RF-01, RF-02, RF-03, RF-06, RF-08 e migração RNF-05. Resolve a maior parte dos casos sem custo de LLM.
2. **Fase 2, RAG:** RF-04, RF-05, RF-10 e calibração RNF-04.
3. **Fase 3, interface:** RF-07 e RF-09.

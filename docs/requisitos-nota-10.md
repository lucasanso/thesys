# Requisitos: do 7 ao 10 na avaliação do pesquisador

Versão 0.2 · 17/12/2026 · Complementa [escopo.md](escopo.md), [benchmark.md](benchmark.md), [requisitos-gpu-qualidade-custos.md](requisitos-gpu-qualidade-custos.md) e [analise-arquitetura-nota-10.md](analise-arquitetura-nota-10.md). Referência de código: `develop` em `4dbb311`.

**Mudanças da versão 0.2** (seção 6.1 da análise de arquitetura): linha de base com intervalo e aviso de vazamento; tamanhos de amostra dimensionados pelo limite inferior do intervalo; trilha de treino; regras contra contaminação e circularidade; âncora externa (SciFact); fluxo único como pré-requisito de R-30 e R-40.

## 1. Objetivo e restrição

A avaliação atual dá nota 7 ao Thesys para o uso proposto, a revisão assistida de teses. Os motivos:

- 77,1% de acerto na rodada `r4` (108 de 140 casos), com 12 indeterminadas;
- 59 de 103 citações da tese real localizadas, de um teto de cerca de 81;
- metadados incompletos: 178 de 188 artigos sem autores antes da correção P1;
- metas do escopo (Recall@20, macro-F1, precisão de contradição) sem medição;
- coerência interna e aderência ao referencial teórico fora do escopo.

Este documento lista o que falta para a nota 10. **Restrição:** nenhum requisito depende de anotação humana nem de validação científica. Todo critério de aceite é verificado por teste automatizado ou benchmark reproduzível, sobre artigos e teses diferentes dos usados até aqui. O gabarito vem de três fontes: a estrutura do próprio documento (referências marcadas em XML), a construção do caso (perturbações com rótulo conhecido) e a concordância entre execuções.

Estado: **Pendente**, **Em andamento** ou **Feito**.

## 2. Definição de nota 10

A solução recebe nota 10 quando, no **conjunto de validação externo** (seção 3), sem ajuste olhando esse conjunto:

| Métrica | Atual | Meta 10 |
|---|---|---|
| Acerto total da classificação | 77,1% (bench interno, IC 95% 68,2–85,7%; validação com vazamento, ver nota) | ≥ 92% |
| Macro-F1 entre as classes | não medido | ≥ 0,90 |
| Precisão de «sustentada» | não medido | ≥ 0,97 |
| Precisão de «contraditória» | 0 falsas em 140 | ≥ 0,95, com 0 falsas nos casos de controle |
| Taxa de indeterminadas | 8,6% (12/140) | ≤ 3% |
| Fontes inventadas | 0 | 0 |
| Citações localizadas / localizáveis | 59 / ~81 (73%) | ≥ 97% |
| Vínculo com o artigo errado | 1 em 59 | ≤ 0,5% |
| Recall@20 da página da evidência | não medido | ≥ 95% |
| Autores, ano e título extraídos corretamente | autores ausentes em muitos | ≥ 95% por campo |
| Reprodutibilidade (mesma entrada, mesmo veredito) | não medido | ≥ 98% |

Toda meta é reportada com intervalo de 95% por bootstrap de grupos (documento de origem). A meta vale para o limite inferior do intervalo, não para a média. O cálculo está em `thesys.case_metrics`.

**Nota sobre a linha de base.** A validação da `r4` (74,3%) não mede generalização: o corte por índice par e ímpar punha os mesmos 40 artigos e as mesmas paráfrases nos dois lados. O executor versionado (`eval/runner/run_cases.py`) divide por documento de origem. A primeira rodada no corpus externo passa a ser a linha de base.

### 2.1 Tamanho de amostra

Para que o limite inferior do intervalo de Wilson atinja cada meta, com efeito de grupo 2:

| Meta | Valor real suposto | Casos necessários |
|---|---|---|
| Acerto ≥ 92% | 94% | 1.414 |
| Precisão de «sustentada» ≥ 0,97 | 0,985 | 994 «sustentada» previstos |
| Precisão de «contraditória» ≥ 0,95 | 0,98 | 406 «contraditória» previstos |
| Indeterminadas ≤ 3% | 1,5% | 994 |
| Citações localizadas ≥ 97% | 98,5% | 994 citações |
| Vínculo errado ≤ 0,5% | 0,1% | 2.389 citações |
| Recall@20 ≥ 95% | 97,5% | 584 |
| Reprodutibilidade ≥ 98% | 99% | 1.506 casos repetidos |

Com os 140 casos atuais nenhuma meta é verificável: o intervalo de Wilson do acerto da `r4` vai de 69,5% a 83,3%.

### 2.2 Regras contra resultados inflados

- **Contaminação.** O conjunto de validação usa só documentos publicados depois da data de corte do modelo julgador (`JUDGE_CUTOFF` em `eval/corpus/split.py`). O relatório registra essa data.
- **Circularidade.** O modelo que gera ou confere os casos é de família diferente do julgador (`GEN_MODEL` e `CHECK_MODEL` em `eval/corpus/cases.py`). As transformações por regra determinística (número, negação, população) têm prioridade sobre as geradas por LLM.
- **Âncora externa.** O sistema também é medido num conjunto público rotulado por especialistas (SciFact). Se o acerto no SciFact ficar muito abaixo do acerto nos casos construídos, os casos construídos estão fáceis demais.

## 3. Corpus de avaliação sem anotação humana

### R-01 Corpus externo com gabarito estrutural · Pendente

Montar um corpus de artigos e teses de acesso aberto que tragam as referências em formato estruturado, para que o vínculo citação → obra citada saia do próprio documento:

- artigos de PubMed Central e SciELO em JATS XML, com `<xref ref-type="bibr">` ligando cada citação no texto à entrada da bibliografia, e PDFs das obras citadas que também sejam de acesso aberto;
- teses e dissertações de repositórios institucionais (BDTD, repositórios de universidades) em português e inglês, com referências em ABNT, APA e numéricas, cujos artigos citados estejam disponíveis;
- pelo menos 150 documentos citantes, 2.400 citações e 800 obras citadas, distribuídos em ao menos 5 áreas (saúde, educação, engenharia, ciências sociais e exatas).

Medido em 17/12/2026: só cerca de 3% das revisões de acesso aberto do PMC têm 70% ou mais das obras citadas também no subconjunto aberto (4 de 133 na área de saúde). O critério de 70% exige completar as obras citadas com outras fontes abertas (OpenAlex, SciELO, arXiv) além do PMC.

O `eval/corpus/build.py` baixa esse corpus a partir de uma lista versionada de identificadores (PMCID, DOI ou handle), com hash de cada arquivo. Os PDFs não entram no git.

**Aceite:** um comando reconstrói o corpus a partir da lista e confere todos os hashes. Um teste falha se algum documento citante tiver menos de 70% das obras citadas disponíveis.

### R-02 Separação rígida entre ajuste e validação · Pendente

- O corpus é dividido por **documento citante e por área**: nenhum documento, autor ou periódico aparece nos dois lados.
- Uma área inteira fica só na validação, para medir generalização.
- O conjunto de validação fica cifrado no repositório (ou fora dele). Só o comando de liberação o lê, e cada leitura fica registrada com o commit testado.

**Aceite:** um teste confere que nenhum identificador de documento, DOI ou sobrenome de primeiro autor aparece nos dois conjuntos.

### R-03 Casos de classificação gerados com rótulo conhecido · Pendente

Gerar os casos de veredito a partir de pares reais (frase citante, passagem da obra citada). Cada perturbação define o rótulo por construção:

| Transformação da frase original | Rótulo esperado |
|---|---|
| Paráfrase sem mudança de sentido (gerada e conferida por concordância de dois modelos diferentes) | sustentada |
| Número alterado na mesma medida | contraditória |
| Sentido invertido (aumenta → diminui, associado → não associado) | contraditória |
| Generalização da população ou das condições | parcial |
| Correlação transformada em causa | não sustentada |
| Afirmação de outro artigo atribuída a esta fonte | fora do escopo da fonte |
| Citação removida | sem referência |
| Referência a obra ausente da biblioteca | fonte não disponível |

- Pelo menos 1.500 casos, com no mínimo 1.000 «sustentada» previstos, 400 «contraditória» e 80 de cada outra classe (seção 2.1).
- Casos de controle: frases sustentadas com ruído de PDF (hifenização, ligaduras, duas colunas, números de linha), para medir falsas contradições.
- Uma fração dos casos usa a frase citante original, sem perturbação, como «sustentada» real.

**Aceite:** o gerador é determinístico por semente. Um teste confere a distribuição por classe e que cada caso guarda a transformação aplicada.

### R-04 Remoção do ruído conhecido do gabarito · Pendente

Os problemas de gabarito listados na rodada `r4` deixam de contar como erro do sistema:

- obras com duas versões (idiomas diferentes, preprint e publicada) são agrupadas no gabarito como uma obra só;
- citações geradas seguem a norma do documento citante (ABNT: «SILVA FILHO, 2009»);
- casos «sustentada» cuja paráfrase inverte o sentido são descartados quando os dois modelos verificadores discordam.

**Aceite:** a rodada `r4` repetida com o gabarito corrigido mostra quantos dos 32 erros eram ruído. O número fica registrado neste documento.

### R-05 Trilha de treino · Pendente

Os artigos e teses da internet também servem para ajustar os modelos locais, sempre no conjunto de ajuste e nunca no de validação (seção 6.3 da análise de arquitetura):

| # | O que treinar | Rótulo |
|---|---|---|
| T-01 | Reranker ajustado | Trecho que o NLI e o BM25 apontam para a frase citante; negativos difíceis da mesma obra |
| T-02 | Verificador local (mDeBERTa) | Rótulo da transformação de R-03, em português e inglês |
| T-03 | Destilação do julgamento | Veredito do modelo forte aceito só quando coincide com o rótulo da transformação |
| T-04 | Decisor calibrado | Rótulo da transformação, sobre os sinais de cada etapa |
| T-05 | Extração de metadados e referências | Campos do JATS |
| T-06 | Limiares e pesos da busca | Hit@k e falsos positivos |

**Aceite:** cada modelo treinado só substitui o original se melhorar o limite inferior do intervalo na validação, com o mesmo comando. Os pesos ficam no volume de modelos com o hash do conjunto de treino.

## 4. Requisitos funcionais

### 4.1 Extração e metadados

#### R-10 Metadados por fonte externa · Pendente

Completar autores, ano, título e DOI que o extrator não encontra:

- cruzar com uma cópia local de metadados abertos (Crossref, OpenAlex) por DOI, e por título quando não houver DOI;
- nunca sobrescrever o que o pesquisador editou;
- marcar a origem de cada campo (PDF, Crossref, OpenAlex, manual).

Se a política de privacidade do projeto não permitir consulta externa, o recurso fica desligado e a meta vale só para o extrator local.

**Aceite:** no corpus R-01, ≥ 95% de acerto em autores (primeiro autor), ano e título, comparando com o JATS.

#### R-11 Extração robusta a layout · Pendente

Cobrir no benchmark de extração: duas colunas, tabelas, notas de rodapé, cabeçalhos repetidos, páginas digitalizadas com OCR e PDFs gerados por LaTeX e por Word.

**Aceite:** a ordem de leitura do texto extraído coincide com o texto do JATS em ≥ 98% das frases, medido por alinhamento. Nenhum PDF do corpus fica com menos de 95% das páginas indexadas.

### 4.2 Citações

#### R-20 Localização das citações · Pendente

Fechar a diferença entre 59 e cerca de 81 citações localizadas:

- aceitar variações de sobrenome: partículas (de, da, van), sobrenomes compostos, acentos, «Filho» e «Júnior»;
- tolerar ano divergente em um quando título ou coautores confirmam a obra;
- resolver citações numéricas, autor-data, notas de rodapé e «apud»;
- quando a lista de referências não existir, localizar a obra só pelo marcador e pelo conteúdo.

**Aceite:** no corpus R-01, ≥ 97% das citações com obra disponível localizadas e ≤ 0,5% ligadas à obra errada. A tese real usada hoje chega a ≥ 78 de 81.

#### R-21 Citação herdada e implícita · Pendente

Ligar à fonte as afirmações que dependem de uma citação anterior do mesmo parágrafo, conforme [requisitos-citacoes-implicitas.md](requisitos-citacoes-implicitas.md).

**Aceite:** no corpus R-01, onde o JATS marca a citação numa frase e as frases seguintes do parágrafo tratam do mesmo resultado, ≥ 90% das frases seguintes recebem a obra correta.

### 4.3 Recuperação da evidência

#### R-30 Recuperação do trecho certo · Pendente

Resolver os cerca de 7 casos de `r4` com o artigo errado ou sem atribuição:

- consulta em várias formulações (frase original, versão traduzida, entidades e números extraídos);
- reranking que favorece trechos com os mesmos números e a mesma população da afirmação;
- busca restrita à obra citada primeiro, e na biblioteca inteira só quando a restrita não tiver evidência suficiente.

**Aceite:** Recall@20 ≥ 95% e Recall@8 ≥ 90% da página da evidência no conjunto de validação. Nos casos sem citação, o artigo de origem aparece entre os 3 primeiros em ≥ 85%.

### 4.4 Julgamento

#### R-40 Menos indeterminadas sem perder precisão · Pendente

- Decompor afirmações compostas em proposições e julgar cada uma (já previsto no escopo, sem medição).
- Quando a evidência for insuficiente, buscar de novo com outra formulação antes de declarar indeterminada.
- Um motivo de indeterminação só é aceito se pertencer à lista fechada do relatório.

**Aceite:** indeterminadas ≤ 3% e precisão de «sustentada» ≥ 0,97 no conjunto de validação.

#### R-41 Calibração da confiança · Pendente

A confiança exibida deve corresponder ao acerto observado.

**Aceite:** erro de calibração esperado (ECE) ≤ 0,05 no conjunto de validação. Na faixa de confiança alta, acerto ≥ 98%.

#### R-42 Reprodutibilidade · Pendente

**Aceite:** três execuções do conjunto de validação com o mesmo modelo dão o mesmo veredito em ≥ 98% dos casos. A troca do provedor da LLM por outro de qualidade equivalente não reduz o macro-F1 em mais de 0,03.

### 4.5 Cobertura do que o orientador revisa

#### R-50 Coerência interna da tese · Pendente

Detectar afirmações da tese que se contradizem entre seções (por exemplo, um número no resumo diferente do número nos resultados).

**Aceite:** em teses do corpus com contradições inseridas por construção (número alterado em uma das ocorrências), ≥ 90% detectadas e ≤ 2% de alarmes nos documentos sem alteração.

#### R-51 Aderência ao referencial teórico · Pendente

Sinalizar conceitos, hipóteses e métodos usados na tese que não aparecem nas obras do referencial nem são definidos no texto.

**Aceite:** em teses do corpus em que a definição de um conceito foi removida por construção, ≥ 85% sinalizadas. Em teses intactas, ≤ 5% de alertas por capítulo.

## 5. Requisitos de processo

### R-60 Benchmark como portão de CI · Pendente

- O conjunto de ajuste roda a cada PR para `develop`, com os limites da seção 2 configurados em `thesys.benchmark`. A queda além do intervalo de confiança reprova o PR.
- O conjunto de validação roda apenas na liberação para `main`, e o resultado fica em `docs/resultados/` com o commit, o modelo e o custo.
- O benchmark de citações (sem modelo) roda em todo push.

**Aceite:** um PR que piora o macro-F1 de ajuste em mais de 0,02 falha no CI.

### R-61 Testes de regressão por erro encontrado · Pendente

Todo erro corrigido a partir do benchmark ganha um caso mínimo em `backend/tests/`, sem rede nem LLM, como já feito em `test_evidence_alignment.py`.

**Aceite:** cada item da tabela de problemas tem um teste que o referencia.

### R-62 Organização da avaliação · Pendente

- Os resultados de cada rodada (`out-r*.json`, `meta_v*.json`) vão para `docs/resultados/<rodada>/` com um resumo, ou saem do repositório.
- Os scripts de diagnóstico de uso único (`diag*.py`, `pdf_old.py`) são removidos ou viram comandos documentados.

**Aceite:** `eval/` contém só geradores, executores e listas de entrada versionadas.

## 6. Requisitos não funcionais

| # | Requisito | Meta |
|---|---|---|
| RNF-01 | Tempo de auditoria de uma tese de 150 páginas com 200 citações | ≤ 20 min na máquina de referência |
| RNF-02 | Custo da LLM por tese desse tamanho | ≤ US$ 0,50 |
| RNF-03 | Tempo de resposta do chat | ≤ 10 s no p95 |
| RNF-04 | Reexecução de auditoria sem mudanças | 0 chamadas novas à LLM (já testado em `check_live_audit.py`) |

**Aceite:** os quatro números saem do mesmo comando de liberação da R-60 e ficam no relatório.

## 7. Ordem sugerida

1. R-01, R-02, R-03 e R-04: sem corpus externo, nenhuma outra meta é verificável. Junto, o fluxo único de verificação (O-01 da análise), pré-requisito de R-30 e R-40.
2. R-60 e R-62: o portão de CI impede regressões durante o resto do trabalho.
3. R-10, R-11 e R-20: metadados e localização têm o maior ganho para o pesquisador.
4. R-30 e R-40: recuperação e indeterminadas.
5. R-41, R-42 e RNF.
6. R-50 e R-51: ampliam o escopo para o que hoje fica com o orientador.

## 8. Limite desta abordagem

Sem anotação humana, o gabarito mede a solução contra a estrutura dos documentos e contra perturbações com rótulo conhecido. Isso cobre bem a localização, a recuperação e os erros claros (números, sentido, causalidade, generalização). Os julgamentos sutis, como a diferença entre «parcial» e «sustentada» em textos interpretativos de ciências humanas, ficam medidos só de forma indireta. A nota 10 deste documento significa: **todas as metas automáticas atingidas no corpus externo**.

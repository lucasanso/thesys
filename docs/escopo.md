# Escopo e critérios de aceite

O MVP apoia um pesquisador. A biblioteca, os documentos originais e os relatórios são mantidos localmente. A API de linguagem pode receber trechos selecionados quando o projeto tiver consentimento explícito e o operador configurar um provedor autorizado.

O fluxo começa pela importação da biblioteca e da tese. O pesquisador seleciona o escopo, inicia uma auditoria e revisa as afirmações, classificações e evidências no PDF. O índice de fidelidade usa as classes sustentada, parcial, contraditória e não sustentada. A cobertura inclui também os casos indeterminados no denominador.

Para revisar um trecho colado da tese, importe os artigos citados na Biblioteca e forneça as referências em **Mais opções de escopo** quando estiverem fora do trecho. A auditoria confronta afirmações verificáveis com passagens da fonte citada. Uma afirmação sem citação recebe a classe **sem referência**, e uma citação sem artigo correspondente na biblioteca fica como **fonte não disponível**. Quando a referência é ambígua, cada artigo candidato é avaliado e a auditoria mantém o único que trata da afirmação, marcando a escolha para confirmação. Quando a fonte localizada trata de outro assunto, a afirmação fica **fora do escopo da fonte**. Afirmações compostas são avaliadas por proposição. O relatório agrupa as indeterminações restantes por motivo. Alertas de contradição e falta de sustentação exigem evidência para revisão humana.

A [análise de estilo](analise-de-estilo.md) pode ser executada sobre o mesmo trecho em **Ferramentas**. O índice estilístico sinaliza padrões de escrita. Percentuais dependem de uma calibração validada para um corpus comparável, e a autoria continua a exigir avaliação humana.

A fidelidade às referências cobre afirmações localizadas nas fontes. A coerência interna entre passagens da tese e a aderência dos conceitos, hipóteses e métodos ao referencial teórico completo seguem como critérios de revisão humana.

A validação científica requer pelo menos 100 afirmações anotadas por especialistas. As metas iniciais são Recall@20 de 95%, macro-F1 de 0,85 e precisão de 95% nos alertas de contradição. A equipe deve também validar isolamento entre projetos, restauração de backup e desempenho na máquina de implantação. O resultado serve à revisão assistida por um orientador humano.

A [especificação v1.2](requisitos_orientador_academico_v1_2.docx) detalha os requisitos, a arquitetura e os critérios de liberação.

## Indicador de possível alucinação

Cada resultado recebe `hallucination_risk` (`alta`, `moderada` ou vazio) e os sinais que o justificam: citação sem entrada nas referências da tese, fonte citada que não trata do assunto, fonte (ou biblioteca) que contradiz a afirmação, nenhum trecho que a sustente, valor numérico divergente ou ausente na fonte. Um sinal forte (referência inexistente, fonte fora do assunto, contradição da fonte citada, número divergente) ou dois sinais quaisquer tornam o risco alto. O indicador aponta conteúdo sem lastro verificável; não afirma se o texto foi escrito por pessoa ou gerado por IA.

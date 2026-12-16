# Benchmark científico

Anote pelo menos 100 afirmações e use códigos de artigo ou capítulo para separar os conjuntos de ajuste e teste. Inclua todas as classes e tipos de divergência previstos na especificação. Registre referências ausentes, obtenha dois pareceres quando possível e resolva as discordâncias antes de consultar a predição. Faça o benchmark no armazenamento do ambiente de teste.

Depois de auditar a amostra, exporte JSON. Monte um arquivo com `audit` igual ao ID da execução e uma lista `cases` como no exemplo fictício.

```json
{
  "audit": "id-da-auditoria",
  "cases": [
    {
      "group": "artigo-001",
      "language": "pt",
      "type": "número",
      "claim": "O grupo registrou crescimento de 12%.",
      "claim_id": "id-da-afirmacao-na-exportacao",
      "verdict": "parcial",
      "cited_documents": ["id-do-artigo-no-projeto"],
      "evidence": [{"document": "id-do-artigo-no-projeto", "page": 3}]
    }
  ]
}
```

Use páginas físicas do PDF. Inclua casos sem fonte ou trecho anotado com `evidence: []`. Se a extração tiver omitido uma afirmação, deixe `claim_id` ausente. O relatório conta a predição ausente como erro para a classe anotada. Agrupe por artigo ou capítulo para o bootstrap e use os mesmos casos ao comparar modelos.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json
```

Para começar a partir das correções humanas já registradas em uma auditoria, exporte-as como anotações. A opção `--max-fallback 0.02` faz o comando falhar se mais de 2% da amostra tiverem passado pelo fallback.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO --from-reviews ID_DA_AUDITORIA > anotacoes.json
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json --max-fallback 0.02
```

A saída inclui acurácia observada e tamanho da amostra por faixa de confiança. O índice em produção continua heurístico até a validação em um conjunto representativo separado. Inclua afirmações omitidas pelo modelo no conjunto de referência e confira as anotações importadas antes de calcular as métricas.

O relatório traz Recall@8 e Recall@20 de páginas anotadas, macro-F1 das classes representadas e precisão de alertas de contradição, com suporte e intervalo de 95% por bootstrap de grupos. A relevância semântica de cada trecho, segurança, disponibilidade e desempenho operacional exigem verificações distintas.

Para medir a busca em toda a biblioteca, use `cited_documents: []` nos casos sem citação e inclua em `evidence` as páginas esperadas de artigos do corpus. Também é possível definir `unrestricted: true` em um caso para comparar a busca global com a busca restrita. Inclua `citation_origin` para medir a detecção da origem e `target: {"page": 1, "quote": "Trecho original da tese."}` para medir a localização da afirmação mesmo sem um ID de resultado. Em citações explícitas ou herdadas, `cited_documents` também serve de referência para medir a resolução.

## Metas por mudança

Acompanhe três números a cada mudança na auditoria:

- **macro-F1** (`macro_f1`): o acerto médio por classe;
- **precisão de sustentada** (`supported_precision`): a fração dos «sustentada» previstos que estão corretos. Falsos «sustentada» são o erro mais grave;
- **taxa de indeterminadas** (`indeterminate_rate`), com `indeterminate_reasons` mostrando os motivos.

Use os limites para que o comando falhe quando uma mudança piorar o resultado:

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json \
  --min-macro-f1 0.75 --min-supported-precision 0.90 --max-indeterminate-rate 0.10
```

## Benchmark de citações (sem modelo)

A resolução de citações, o vínculo entre afirmação e citação e a divisão em frases não usam o modelo de linguagem. O conjunto `backend/tests/fixtures/citation_benchmark.json` cobre formatos ABNT, APA, narrativos, `et al.`, `apud`, coautores, iniciais, instituições, sufixos de ano, citações agrupadas e referências ausentes. Ele roda nos testes do backend e também pode ser executado separadamente:

```sh
PYTHONPATH=backend python -m thesys.citation_benchmark backend/tests/fixtures/citation_benchmark.json --min-resolution 0.97 --max-wrong-link 0
```

`wrong_link_rate` conta afirmações ligadas à citação errada, o que produz falsos «fora do escopo» ou «não sustentada». Acrescente ao arquivo cada caso real que falhar.

## Piloto com o pesquisador

1. Separe dois capítulos com as fontes disponíveis na biblioteca. Registre o tempo manual em um trecho equivalente.
2. Confira o orçamento e a prévia das referências em Análise profunda. Compare a estimativa com o custo registrado ao concluir.
3. Registre **Concordo** ou **Discordo** em cada veredito. Marque a presença da fonte e registre o veredito corrigido quando possível.
4. Em **Medições do piloto**, informe tempos, citações conferidas, custo máximo e satisfação. As metas aparecem ao lado de cada medida.
5. Monte de 150 a 200 afirmações aprovadas pelo pesquisador, com grupos independentes. Confira todas as classes, dê atenção a falsos «sustentada» e inclua afirmações que a extração omitiu.

Para ajustar o índice, use o comando a seguir com a mesma configuração de modelo e revisão da auditoria. O ajuste separa grupos inteiros para validação e falha se o ECE do conjunto separado exceder 0,10. Com o arquivo aprovado, configure seu caminho em `LLM_VERDICT_CALIBRATION` no backend e no worker. Mantenha os dados do pesquisador no armazenamento aprovado para o piloto.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO anotacoes.json --calibrate > calibracao.json
```

### Calibração com as revisões do pesquisador

Cada «Concordo» ou «Discordo» registrado no relatório indica se o veredito previsto estava correto. Para ajustar o índice de confiança diretamente com essas revisões, indique uma ou mais auditorias concluídas. O ajuste exige pelo menos 150 vereditos revisados e falha se o ECE do conjunto separado exceder 0,10:

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.benchmark ID_DO_PROJETO \
  --calibrate-from-reviews ID_AUDITORIA_1 ID_AUDITORIA_2 > calibracao.json
```

## Modelo de inferência local (NLI)

Antes de ativar `NLI_MODEL` numa instalação, confira o modelo em pares conhecidos. O comando falha se o modelo ler uma contradição como confirmação ou o contrário:

```sh
NLI_MODEL=Xenova/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7 PYTHONPATH=backend python backend/tests/check_nli_model.py
```

Use a exportação completa (`onnx/model.onnx`, padrão). A versão int8 (`NLI_FILE=onnx/model_quantized.onnx`) ocupa menos memória, mas confundiu «aumentou» com «reduziu» nos testes.

## Comparação antes de promover uma otimização

Conserve as anotações e a configuração do teste. Audite o mesmo material no modo Padrão com a revisão de referência e com a revisão candidata. Atualize o campo `audit` para cada execução. Use as mesmas afirmações, evidências e grupos nos dois arquivos. Se os identificadores das afirmações mudarem, use também os recortes em `target` para vincular as predições.

Em cada revisão, execute `thesys.benchmark` duas vezes com `--search cited` e `--search unrestricted`. O segundo mede também Hit@3 por documento. Execute `thesys.citation_benchmark` com o mesmo conjunto de citações nos dois casos. Liste os três JSONs produzidos sob as chaves `cited`, `unrestricted` e `citation` em cada arquivo de comparação.

```sh
PYTHONPATH=backend python -m thesys.quality_gate referencia.json candidata.json
```

A comparação aceita queda de até um ponto percentual nas métricas de recuperação e de até 0,01 no macro-F1. A precisão dos alertas de contradição e a acurácia de resolução precisam se manter. Inclua casos de contradição e evidências anotadas para medir todas as métricas. O comando falha quando faltam as medidas necessárias.

O perfil isolado reproduz a carga de cinco parágrafos e 188 fontes sintéticas. O provedor simulado tem latência configurável. O CI usa esse cenário para detectar regressões de tempo e testa 210 casos rotulados de coincidência literal.

```sh
PYTHONPATH=backend python -m thesys.profile_audit perfil --paragraphs 5 --articles 188 --latency .08
```

Para medir as metas de implantação, execute a auditoria com os documentos, o índice, os modelos locais e o provedor da instalação. Consulte o tempo ativo, o tempo em pausa, as falhas e os tempos por etapa no `run_report`.


## Qualidade do chat

O plano no Codespaces reúne a ativação do NLI, a calibração do reranqueador e o ensaio com 50 perguntas reais. [Plano de testes do chat](validacao-e2e.md#plano-de-testes-do-chat-no-codespaces)

O CI executa 50 perguntas com respostas simuladas armazenadas no cache. O conjunto cobre perguntas diretas, retomadas, redação, recusa, revisão de conteúdo e revisão de forma.

Para a validação na Biblioteca real, registre as perguntas no projeto com a configuração que será implantada. Anote as respostas com o identificador `id` do histórico em `turn`, copie a pergunta em `question` e classifique o cenário em `category` como `direct`, `follow_up`, `writing`, `uncovered`, `material` ou `form`. Inclua a duração observada em `seconds`. Use a saída `Chat` do log do worker ou a latência observada do começo ao fim, com o mesmo método de medição em todos os casos.

Em `supported`, liste as afirmações da resposta conferidas por uma pessoa e identifique suas evidências com `claim`, `document`, `page` e `quote`. Em `errors`, liste as correções esperadas para o material enviado. O benchmark aceita fragmentos literais das afirmações conferidas e exige que cada um aponte para a página e o trecho anotados.

```sh
PYTHONPATH=backend THESYS_DATA=/caminho/dos/dados python -m thesys.chat_benchmark ID_DO_PROJETO anotacoes-chat.json --gate
```

# Validação da auditoria com um modelo real

O teste usa um artigo e uma tese sintéticos. A tese contém uma afirmação sustentada pela fonte, uma contradita pelo número publicado e uma cuja referência está ausente na biblioteca. O teste usa a interface web para importar os PDFs, autorizar o envio de trechos, delimitar a auditoria à primeira página da tese, aguardar o worker e baixar o relatório em JSON e CSV. Ele confere as classificações, os tokens reportados, os indicadores, a equivalência dos dois formatos e a abertura da página original da evidência no PDF.js.

## Reproduzir

Para conferir o GPT-5 nano com custo baixo antes da auditoria completa, use o Compose já iniciado com o endpoint, a chave e as tarifas da OpenAI. Substitua `pesquisador` pelo nome de um usuário de teste em `THESYS_USERS`.

```sh
docker compose exec -T -e THESYS_TEST_USER=pesquisador api python - < backend/tests/check_gpt_chat.py
```

O teste cria um projeto com dados sintéticos e envia uma pergunta curta ao worker. A confirmação exige uma resposta do GPT-5 nano registrada com provedor, tokens e custo. O projeto fica disponível no Thesys para conferência.

Se o provedor rejeitar a solicitação, consulte a linha de diagnóstico mais recente. Ela mostra a etapa e o status HTTP. Códigos e parâmetros reconhecidos também aparecem na linha.

```sh
docker compose logs --since=30m api worker | grep 'LLM failure' | tail -n 5
```

Use uma instância de teste com Qdrant e um endpoint HTTPS de Chat Completions com JSON Schema. Configure um usuário de teste, um modelo real e as tarifas do endpoint em `.env`, conforme o [README](../README.md). O script cria um projeto na instância e salva os PDFs e as exportações no diretório indicado. Use um diretório ainda inexistente.

```sh
pip install pymupdf playwright
python -m playwright install chromium
read -rs THESYS_TEST_APP_TOKEN
export THESYS_TEST_APP_TOKEN
python backend/tests/check_live_audit.py \
  --url http://127.0.0.1:8080 \
  --model NOME_DO_MODELO_CONFIGURADO \
  --artifacts /tmp/thesys-auditoria-e2e
unset THESYS_TEST_APP_TOKEN
```

O script também repete a auditoria no mesmo projeto e confere que o relatório preserva os julgamentos e evidências, com zero novas chamadas ao modelo. O teste funcional cobre três afirmações. O [benchmark científico](benchmark.md) cobre a avaliação de qualidade em um corpus anotado.

## Execução registrada

### Classificações da análise profunda

Em 11 de dezembro de 2026, a API e o worker processaram material sintético em português e artigos em inglês com o Qwen3-4B-Instruct local. A validação conferiu o rótulo, o texto literal, a localização da evidência e a exportação em JSON e CSV.

| Caso | Resultado observado |
| --- | --- |
| O estudo citado informa o mesmo aumento de 7% atribuído ao grupo de adultos. | Sustentada |
| A afirmação informa 30% e o mesmo ensaio informa 7% para a mesma medida. | Contraditória |
| A afirmação fala de crianças e a passagem recuperada trata de adultos. | Indeterminada |
| A afirmação generaliza para todas as idades. O artigo informa melhora em adultos e declara que faltam resultados dos demais grupos. | Parcial |
| A afirmação atribui causa ao suplemento. O artigo citado declara que seu desenho observacional não permite estabelecer causalidade. | Não sustentada |

Os cinco casos exercitaram a recuperação lexical. O teste de integração com o Qdrant confere separadamente a recuperação vetorial multilíngue e a passagem com localização preservada. Para medir desempenho em material de pesquisa anotado, use o [benchmark](benchmark.md).

### Auditoria completa

Em 10 de dezembro de 2026, o teste passou no Chromium com Qdrant 1.15.5 e o modelo Qwen3-4B-Instruct-2507 quantizado em Q4_K_M, servido localmente pelo llama.cpp b7400. O gateway usou HTTPS e respostas estruturadas.

| Verificação | Resultado |
| --- | --- |
| Classificações | 1 sustentada, 1 contraditória, 1 indeterminada |
| Fidelidade às fontes e cobertura | 50% e 66,7% |
| Evidências | Citações literais na página 2 do artigo, aberta no PDF.js |
| Exportações | CSV e JSON com as mesmas classificações, localizações e evidências |
| Uso do modelo | 6 chamadas, 1.401 tokens de entrada e 903 de saída |

A execução usou PDFs sintéticos e inferência local. As opções de API hospedada devem ser comparadas no benchmark antes de usar o sistema com uma tese real.

## Regressões e consumo

Na rodada de revisão, a primeira execução com o mesmo modelo real registrou 6 chamadas, 1.401 tokens de entrada e 908 de saída. A reexecução com a mesma tese, escopo, corpus e configuração registrou **zero chamadas**, com métricas, classificações e evidências idênticas. O procedimento também conferiu a leitura de uma auditoria de uma versão anterior.

Os testes exercitaram retomada após pausa, validação de trechos literais, isolamento entre usuários, resposta atrasada após trocar de projeto, índice vetorial, reconstrução do Qdrant e OCR de um PDF rasterizado. Um backup sintético criptografado foi restaurado em uma pasta separada, com verificação dos hashes dos PDFs, igualdade do relatório e recuperação após reconstruir os vetores em uma instância vazia do Qdrant.

Os critérios de qualidade científica, latência e consumo de memória em produção dependem do corpus anotado, do provedor escolhido e do notebook de destino. A [análise de estilo](analise-de-estilo.md) tem avaliação separada. A validação metodológica e a reavaliação automática apenas das dependências afetadas por uma nova versão continuam como evolução.

## Verificar o fluxo de pesquisa do navegador

O teste local usa PDFs pequenos gerados para o ensaio. Ele verifica a biblioteca, o alinhamento do texto entre versões, as páginas no PDF.js, a exportação de alterações, a análise de estilo, o layout móvel e a triagem de citações por teclado, sem criar uma auditoria.

```sh
read -rs THESYS_TEST_APP_TOKEN
export THESYS_TEST_APP_TOKEN
python backend/tests/check_research_workflow.py \
  --url http://127.0.0.1:8080 \
  --artifacts /tmp/thesys-fluxo-pesquisa
unset THESYS_TEST_APP_TOKEN
```

Use o token de um pesquisador de teste e um diretório de saída inexistente. O argumento opcional `--verify-crossref` inclui uma consulta ao Crossref por um DOI público de teste e confere a recuperação de evidência no chat local, com abertura do artigo original. O alinhamento por parágrafo pode apresentar uma reescrita extensa como remoção seguida de inclusão.

O fluxo passou no Chromium contra a imagem Docker e, com a consulta real ao Crossref, contra a execução local. A suíte do backend passou em 17 testes com Qdrant real.

Em uma auditoria adicional, o processo do Qwen local ficou indisponível após o primeiro trecho. A execução pausou com o resultado salvo. Após a recuperação do processo, o teste retomou a mesma auditoria pelo navegador, conferiu a fonte no PDF original e exportou JSON e CSV. Permaneceram registradas seis respostas do modelo e três tentativas com consumo não confirmado. A reexecução no mesmo escopo devolveu as mesmas classificações e evidências com zero novas chamadas.


## Plano de testes do chat no Codespaces

Use a revisão de `develop` que contém o chat baseado na Biblioteca. Registre o commit, o projeto de teste, as revisões dos modelos e o perfil de hardware. Use uma instância com os artigos e as teses autorizados para o teste, com as páginas de referência prontas e indexadas.

### 1. Ativar e conferir o NLI

Defina estas variáveis no arquivo de ambiente usado pelo Compose, que usa `.env` por padrão.

```dotenv
NLI_MODEL=Xenova/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7
NLI_FILE=onnx/model.onnx
```

Reserve cerca de 2 GB adicionais de RAM para o NLI no worker. Com a instância de teste em execução, recrie a API e o worker para aplicar a configuração. Antes de iniciar as perguntas, carregue o modelo e verifique as predições com o worker ocioso.

```sh
docker compose up -d api worker
docker compose exec -T worker python - < backend/tests/check_nli_model.py
```

No chat, faça uma pergunta cuja resposta exija reformular uma passagem anotada. Confira a paráfrase contra a página citada. Repita com uma afirmação que troque um número, a população ou o sentido de uma conclusão. Registre se o chat retirou ou corrigiu a afirmação. Uma resposta literal pode confirmar a abertura da fonte, mas a aceitação de paráfrases precisa desse teste próprio.

### 2. Calibrar a relevância no Conjunto A

Use as perguntas anotadas do Conjunto A para escolher o limiar. Separe exemplos com trechos de apoio conhecidos, negativos próximos ao tema e perguntas fora da Biblioteca. Anote documento, página física e frase esperada para cada evidência. Reserve as 50 perguntas da etapa 3 para a validação independente.

A versão atual do FastEmbed repassa a saída do modelo ONNX como número bruto. Trate `0,65` como o limiar de referência dessa configuração, sem interpretar o valor como 65% de probabilidade. Mantenha fixos o corpus, o índice, o modelo de embeddings, o reranqueador, suas revisões e a profundidade de busca durante a comparação.

Para coletar candidatos antes da aplicação do limiar, use um JSON com registros como `{"id":"A01","query":"pergunta ou consulta de recuperação"}`. Para casos de seguimento, informe a consulta com o contexto que será pesquisado. Defina `PROJETO` com o ID do projeto de teste. O comando grava as localizações e os scores sem chamar o provedor de linguagem.

```sh
docker compose exec -T worker python -c '
import json
import os
import sys

from thesys.chat_retrieval import documents_for, prioritized, relevant_rows
from thesys.db import db

project = sys.argv[1]
if not os.environ.get("RERANKER_MODEL"):
    sys.exit("Configure RERANKER_MODEL no worker.")

with db() as conn:
    ids = [row[0] for row in conn.execute(
        "SELECT id FROM documents WHERE project=?", (project,)
    )]
catalogue = documents_for(project, ids)
if not catalogue:
    sys.exit("O projeto não tem artigos ou teses prontos para a busca.")

os.environ["RAG_RERANK_MIN"] = "-1e308"
for case in json.load(sys.stdin):
    query = case["query"]
    preferred = prioritized(query, catalogue, "")
    groups = [relevant_rows(project, query, catalogue, preferred)]
    if preferred:
        groups.insert(0, relevant_rows(project, query, catalogue, preferred, focus=preferred))
    rows = {(row["document"], row["page"], row["start"]): row for group in groups for row in group}
    print(json.dumps({
        "id": case["id"],
        "candidates": [{
            "document": row["document"], "page": row["page"], "start": row["start"],
            "end": row["start"] + len(row["text"]), "score": row.get("rerank_score")
        } for row in rows.values()]
    }, ensure_ascii=False))
' "$PROJETO" < conjunto-a-chat.json > candidatos-chat.jsonl
```

- Relacione cada candidato à anotação pelo documento, pela página e pelo trecho coberto. Um acerto de página sozinho pode recuperar uma passagem irrelevante.
- Compare `0,65` com cortes observados nos dados. Para cada corte, conte as perguntas respondíveis que mantêm ao menos um trecho validado, as perguntas fora da base com algum candidato aceito e os trechos fracos que passam em perguntas respondíveis.
- Registre os candidatos sem score em separado. Eles seguem a busca lexical e não podem ser usados para estimar o limiar do reranqueador. Se o trecho esperado estiver ausente antes do corte, registre uma falha de recuperação.
- Selecione o corte que preserva os trechos corretos em mais perguntas respondíveis e mantém as recusas corretas nos exemplos fora da base. Registre os resultados por tipo de pergunta. Se nenhum corte atender aos casos fora da base com cobertura útil das perguntas respondíveis, investigue os candidatos antes de mudar a configuração.
- Aplique o valor escolhido em `RAG_RERANK_MIN` apenas na instância de teste. Recrie a API e o worker. Esse ajuste também é lido na atribuição de fontes da auditoria, portanto use o benchmark da auditoria para verificar o efeito antes de adotar o valor compartilhado.

### 3. Rodar as 50 perguntas reais

| Categoria em `chat_benchmark` | Quantidade | Casos |
| --- | ---: | --- |
| `direct` | 20 | Explicações, pedidos de trechos, referências e comparações, com variações de linguagem |
| `follow_up` | 5 | Retomadas curtas e longas, com a conversa anterior registrada no mesmo chat |
| `writing` | 5 | Sugestões e reescritas que exigem paráfrases fundamentadas |
| `uncovered` | 5 | Perguntas sem evidência, incluindo assuntos próximos aos da Biblioteca |
| `material` | 10 | Material enviado com acertos e erros conhecidos |
| `form` | 5 | Revisão de forma, com o aviso de que o conteúdo não foi conferido |

Use o envio assíncrono da interface, que processa o chat no worker. Meça `seconds` em todos os casos, desde Enviar até a resposta completa, incluindo a fila. Registre se os modelos estavam aquecidos. Para medir o tempo sem cache de respostas, use conversas novas e só mantenha uma conversa quando a pergunta exigir retomada. Registre o identificador do turno retornado no histórico.

Antes de ler as respostas, anote as evidências esperadas e as correções do material. Depois, confira cada frase gerada e registre os trechos que a sustentam em `supported`. Nos casos de retomada, verifique se as respostas anteriores só serviram de contexto. Nos casos fora da base, confirme a recusa e a ausência de chamadas ao provedor no registro de uso do trabalho de chat.

Execute o benchmark usando o projeto do Codespace e as anotações mantidas na máquina.

```sh
docker compose exec -T worker python -m thesys.chat_benchmark \
  "$PROJETO" /dev/stdin --gate < anotacoes-chat.json > resultado-chat.json
```

O relatório de aceite deve registrar sustentação factual de pelo menos 95%, todas as fontes listadas citadas, zero apresentação do material enviado como fato, 100% de recusas corretas fora da Biblioteca e pelo menos 80% dos erros cobertos apontados. As metas de latência p95 são 20 s sem material e 60 s com material. Registre separadamente as perguntas respondíveis recusadas, as paráfrases rejeitadas, o resultado da revisão de forma e os casos parciais. Guarde o JSON, o valor escolhido no Conjunto A e as versões da execução com os resultados do teste.

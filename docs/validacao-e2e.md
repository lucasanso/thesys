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

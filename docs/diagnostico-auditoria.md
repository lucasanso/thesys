# Diagnóstico da auditoria

O relatório distingue falhas de extração, falta de referência, fonte fora do escopo e evidência insuficiente. As falhas de extração aparecem por trecho e no indicador de saúde da análise. Acima de 5%, confira o provedor e os limites antes de reprocessar. É possível reprocessar um trecho ou todos os trechos afetados. O Thesys cria outro relatório e reaproveita os resultados de outras partes.

## Configuração do provedor

| Variável | Valor de referência |
| --- | --- |
| `LLM_BASE_URL` | Base HTTPS da API de Chat Completions. Para a OpenAI, use `https://api.openai.com/v1`. O Thesys aceita também a URL que termina em `/chat/completions`. |
| `LLM_MODEL` | ID exato do modelo que o provedor disponibiliza para o projeto da chave. Para serviços que usam um deployment, informe seu identificador conforme o contrato do endpoint. |
| `LLM_OPENAI_PROJECT_ID` e `LLM_OPENAI_ORG_ID` | Opcionais para a API oficial da OpenAI. Use os IDs do projeto e da organização associados à chave. Deixe vazios para o provedor usar o contexto da própria chave. |
| `LLM_MAX_OUTPUT_CLAIMS` | 8.000 tokens para selecionar e reescrever trechos. Use até 16.000 se os logs registrarem truncamento recorrente em um modelo de raciocínio. |
| `LLM_MAX_OUTPUT_JUDGMENT` | 5.000 tokens para auditar evidências. |
| `LLM_MAX_OUTPUT_CHAT` | 2.400 tokens para o chat. |
| `LLM_IS_REASONING` | A detecção é automática para famílias GPT-5 e o1/o3/o4. Preencha `true` ou `false` se o identificador for um alias. |
| `LLM_SUPPORTS_STRICT_SCHEMA` | `true` usa JSON Schema estrito. `false` usa JSON em objeto. |
| `LLM_RESPONSE_MODE` | Opcional. Aceita `json_schema`, `json_object` ou `prompt` para provedores que só aceitam instrução textual. |
| `LLM_CLAIMS_MODEL` | Modelo opcional para extração, no mesmo endpoint. Configure também `LLM_CLAIMS_PRICE_INPUT` e `LLM_CLAIMS_PRICE_OUTPUT`. |
| `AUDIT_CONCURRENCY` | De 1 a 4 trechos simultâneos. O exemplo de configuração usa 2. |

`LLM_MAX_OUTPUT` fornece o limite comum quando os limites por etapa estão ausentes. O tempo limite aumenta com a saída prevista. A extração solicita raciocínio baixo quando o modelo declara esse suporte. Uma rejeição de JSON Schema pelo provedor permite uma tentativa em modo objeto. O orçamento reserva o limite máximo antes de chamar o provedor e concilia com o uso retornado. O p95 por etapa em Configurações ajuda a ajustar o limite a partir do consumo observado.

Em **Configurações → Provedor do modelo**, **Testar conexão** envia uma resposta de teste pequena, sem conteúdo dos documentos. Se houver um modelo de extração separado, o teste executa uma chamada para cada modelo. Uma falha registrada para a configuração atual bloqueia novas análises que precisem do modelo até o teste passar.

Em caso de HTTP 404, confira a rota de Chat Completions e o ID indicado pelo diagnóstico, em `LLM_MODEL` ou `LLM_CLAIMS_MODEL`. Use o ID do modelo, pois o nome dado à chave no painel do provedor serve apenas para identificar a credencial. Confira o acesso do projeto ao modelo e recrie a API e o worker após editar o `.env`. Depois de testar a conexão, é possível retomar uma auditoria que só registrou chamadas rejeitadas e ainda não guardou resultados ou rascunhos.

## Interpretar os registros

```sh
docker compose logs --since=30m api worker | grep -E 'LLM \{|LLM failure|Claim anchor|Extraction \{'
```

- `finish_reason=length` identifica uma resposta truncada. Quando há mais de um segmento na janela, o Thesys a divide e repete a extração nos recortes.
- `falha_modelo_json` aponta uma resposta sem objeto utilizável. Cercas Markdown e texto ao redor de um objeto único podem ser recuperados.
- `span_invalido` indica coordenadas fora da janela. O registro traz os IDs válidos e os IDs recebidos que puderam ser normalizados. As demais afirmações são mantidas.
- `claim_vazio` aponta uma afirmação sem texto. A reescrita pode cair para o recorte literal com posição já validada.
- `recusa_modelo` distingue uma recusa do provedor. `falha_provedor` registra uma pausa da execução.

Os registros incluem etapa, auditoria, página quando disponível, tokens de saída e tokens de raciocínio. Trechos da tese e texto livre devolvido pelo provedor ficam fora dos logs.

## Evidência e revisão

A busca usa o texto original junto com a afirmação reescrita, reutiliza o vetor da consulta na ampliação e usa o reranqueador local nas duas leituras, quando configurado. O score de busca indica relevância. Uma terceira leitura trata divergências e só consolida o veredito quando concorda com uma leitura anterior sobre a mesma fonte e escopo. A confiança do julgamento aparece separadamente, com fatores que a elevaram ou reduziram. Divergências entre leituras podem ser abertas no relatório.

A prova apresentada é o recorte original da fonte. A correspondência tolera espaços, ligaduras e hifenização de quebra de linha. Diferenças de conteúdo, inclusive valores numéricos, exigem outra evidência verificável. A classe **fora do escopo da fonte** indica que a referência localizada trata de outra população, medida ou condição. **Fonte não disponível** indica que o artigo citado não está identificado na biblioteca. Outros artigos podem aparecer como complementares nessa situação.

A prévia mostra a cobertura das citações, entradas sem citação localizada, citações sem entrada e possíveis divergências de ano ou grafia. O pesquisador pode conferir um DOI no Crossref. A estimativa de custo e tempo usa execuções anteriores do mesmo projeto, fluxo e configuração de modelo. A primeira execução cria o histórico de referência. As escolhas de referência são registradas por material no projeto. Com `GROBID_URL`, a extração também aproveita os metadados e a bibliografia estruturada do serviço GROBID local. A auditoria de citações pode pular trechos sem marcador reconhecível.

O relatório permite filtrar por capítulo e tipo de problema, ocultar pendências técnicas e registrar concordância, discordância e falsos positivos. A aba de medições do piloto compara a revisão assistida com a manual e apresenta as metas que já puderam ser medidas. O visualizador destaca o recorte identificado no PDF quando há coordenadas verificáveis. As exportações PDF e DOCX incluem as evidências e a orientação de revisão, quando disponível. Selecione um capítulo no filtro para exportar seus achados.

## Validação reproduzível

```sh
python -m pip install -r backend/requirements.txt -r backend/requirements-semantic.txt -r backend/requirements-test.txt
PYTHONPATH=backend python -m pytest -q backend/tests
cd frontend && npm run build
```

Com Qdrant disponível, defina `THESYS_TEST_QDRANT_URL` para incluir a validação vetorial. O CI da `develop` executa o teste de contrato com 120 trechos sintéticos e limita o fallback a 2%. Esse teste verifica localização, recuperação e o limite de fallback nas respostas simuladas. A calibração do julgamento por faixa de confiança usa o conjunto revisado descrito no benchmark. [Benchmark](benchmark.md)

Para testar um provedor autorizado com poucas chamadas, use a instância de teste com o modelo e os limites configurados no servidor. O script requer Playwright, Chromium e o token de acesso à instância em `THESYS_TEST_APP_TOKEN`.

```sh
python backend/tests/check_live_audit.py --single-claim --url URL_DE_TESTE --model MODELO --artifacts /tmp/thesys-auditoria
```

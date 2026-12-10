# Validação da auditoria com um modelo real

O teste usa um artigo e uma tese sintéticos. A tese contém uma afirmação sustentada pela fonte, uma contradita pelo número publicado e uma cuja referência está ausente na biblioteca. O teste usa a interface web para importar os PDFs, autorizar o envio de trechos, delimitar a auditoria à primeira página da tese, aguardar o worker e baixar o relatório em JSON e CSV. Ele confere as classificações, os tokens reportados, os indicadores, a equivalência dos dois formatos e a abertura da página original da evidência no PDF.js.

## Reproduzir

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

Os critérios de qualidade científica, latência e consumo de memória em produção dependem do corpus anotado, do provedor escolhido e do notebook de destino. A [análise de estilo](analise-de-estilo.md) tem avaliação separada. As funções evolutivas de consulta bibliográfica externa, análise metodológica e comparação entre versões ainda estão pendentes.

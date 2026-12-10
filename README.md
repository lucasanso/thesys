# Thesys

Orientador acadêmico baseado em evidências para revisão assistida de teses. Importe artigos e uma tese, selecione o escopo da auditoria e confira as evidências no PDF original.

- [Especificação de requisitos v1.2](docs/requisitos_orientador_academico_v1_2.docx)
- [Escopo e critérios de aceite](docs/escopo.md)

## Executar localmente

Requer Docker Engine e Docker Compose. Em Ubuntu Server, reserve 50 GB livres. O perfil semântico baixa modelos ONNX no primeiro uso.

```sh
git clone --branch develop https://github.com/lucasanso/thesys.git
cd thesys
cp .env.example .env
chmod 600 .env
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Substitua o valor de `THESYS_USERS` pelo token gerado. O valor é um objeto JSON que associa cada usuário ao seu token. Guarde o token para entrar pela interface. Para rotacionar, altere o token e recrie API e worker. Cadastre um usuário por pessoa se precisar testar isolamento.

Preencha `LLM_BASE_URL` com o endpoint HTTPS compatível com Chat Completions, por exemplo no formato `https://provedor-autorizado.example/v1`, e configure `LLM_MODEL`, `LLM_API_KEY`, `LLM_BUDGET_USD` e as tarifas de entrada e saída em dólares por milhão de tokens. Confirme suporte a saída JSON Schema estrita, `max_completion_tokens` e contabilização de tokens com o provedor. O orçamento é cumulativo e inclui reservas conservadoras quando o provedor pode ter processado uma solicitação sem retornar o uso. Use chaves e orçamento separados para testes e produção.

```sh
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/api/health
```

Abra `http://127.0.0.1:8080`, entre com o token e crie um projeto.

### Importar a biblioteca para o RAG

1. Abra **Biblioteca → Importar PDFs**. Em **Tipo de documento**, selecione **Artigos científicos**, escolha até dez PDFs por lote e clique em **Importar PDFs**. O limite padrão é 25 MB por arquivo.
2. Aguarde o estado **Disponível**. Com `QDRANT_URL=http://qdrant:6333`, o worker extrai o texto, divide por página e seção, calcula os embeddings localmente e grava os vetores no Qdrant. No primeiro uso, o ambiente baixa os pesos do modelo. A indexação dos artigos funciona sem chave de API de LLM.
3. Confira os metadados extraídos. Ajuste título, autores, ano ou DOI quando necessário para resolver as citações da tese. Se a importação falhar, confira se o PDF é válido e use **Reprocessar**. Páginas digitalizadas ficam marcadas para revisão. Abra o **Chat** e faça uma pergunta sobre um artigo para conferir a página de uma evidência recuperada.

Envie o documento a ser auditado como **Tese** ou cole o texto na biblioteca. As teses passam pela extração de texto, e os documentos classificados como artigos compõem a base de evidências. Para auditar, ative o consentimento do projeto e selecione a tese e o escopo. No relatório, abra as fontes, revise as classificações e exporte CSV ou JSON. Os alertas críticos são suspeitas até a revisão humana.

### Busca semântica

O Compose usa FTS5/BM25, Qdrant, BGE-M3 quantizado em ONNX e BGE Reranker v2 M3 quantizado. Os modelos operam localmente, com lotes pequenos. Em uma máquina sem memória suficiente, defina `EMBEDDING_MODEL=intfloat/multilingual-e5-small` ou deixe `QDRANT_URL` e `RERANKER_MODEL` vazios para operar em modo lexical. Mudanças de embedding precisam reconstruir o índice. Em um ambiente em uso, faça backup e importe novamente o corpus num projeto novo antes de começar novas auditorias. O documento original permanece como evidência primária.

### Desenvolvimento

Instale Python 3.12 e Node 24. Use o mesmo `THESYS_DATA` absoluto e a mesma configuração em API e worker. O Vite encaminha `/api` para a porta 8002.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt pytest
PYTHONPATH=backend pytest -q backend/tests

export THESYS_DATA="$PWD/data"
export PYTHONPATH="$PWD/backend"
export THESYS_USERS='{"pesquisador":"COLOQUE_AQUI_UM_TOKEN_GERADO"}'
# Primeiro terminal, com essas variáveis exportadas
uvicorn thesys.api:app --port 8002
# Segundo terminal, com as mesmas variáveis
python -m thesys.worker
# Terceiro terminal
cd frontend
npm ci
npm run dev
npm run build
```

## Operação e privacidade

- O Nginx é a única porta publicada pelo Compose e só escuta no loopback. Para acesso remoto, configure HTTPS com autenticação via Tailscale ou infraestrutura institucional. SQLite e Qdrant ficam na rede privada do Compose.
- Autorize o provedor antes de habilitar o envio. O consentimento começa desativado e é aplicado a cada chamada. O backend envia recortes e remove padrões de e-mail e CPF. Avalie também a necessidade de anonimizar os arquivos na origem.
- Programe backup diário criptografado do volume `data`. Para consistência entre originais e SQLite, pare `api` e `worker` durante a cópia, preserve todos os arquivos SQLite do volume e reinicie os serviços. Faça o mesmo com o Qdrant se guardar o volume `vectors`. Guarde o backup em armazenamento restrito, defina expiração e teste a restauração em volumes separados. A exclusão no app afeta o armazenamento ativo. As cópias seguem a retenção definida pelo operador e os trechos enviados seguem a política do provedor.
- Monitore espaço em disco, memória, fila, uso reportado e erros em `docker compose logs`. Os eventos do worker registram IDs e tipos de falha sem imprimir os textos. O relatório mostra tokens e custo contabilizados.
- Artigos digitalizados são encaminhados a OCR quando ativado e permanecem marcados para revisão. Seções e referências de PDFs têm extração heurística. Estruturas complexas e tabelas precisam de conferência no original. O destaque posicional só é exibido quando o visualizador encontra uma correspondência única em uma linha. Configure GROBID_URL para enriquecer metadados e referências com um serviço GROBID na rede local, usando o hostname grobid no Compose. O serviço é opcional porque requer memória adicional. O texto e as páginas usados como evidência vêm da extração local do PDF.
- A suíte funcional usa PDFs locais e um provedor simulado. A homologação com provedor real, corpus anotado, restauração de backup e medição no notebook de implantação continua necessária. Até essa validação, use o sistema para revisão assistida.

O [roteiro de benchmark](docs/benchmark.md) descreve como medir recuperação e classificação com uma amostra anotada local.
O [teste de auditoria com um modelo real](docs/validacao-e2e.md) cobre o fluxo de upload, classificação e exportação no navegador.

### Testar a indexação vetorial

O teste vetorial é opcional na suíte e usa modelos ONNX locais. Aponte-o para uma instância Qdrant separada, reservada para testes. Ele importa um PDF, confere a dimensão de 1.024 posições e verifica se o chat encontra a evidência mesmo sem correspondência lexical.

```sh
pip install -r backend/requirements-semantic.txt
THESYS_TEST_QDRANT_URL=http://127.0.0.1:6333 PYTHONPATH=backend \
  pytest -q backend/tests/test_vector_pipeline.py
```

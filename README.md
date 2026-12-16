# Thesys

Orientador acadêmico baseado em evidências para revisão assistida de teses. Importe artigos e uma tese, selecione o escopo da auditoria e confira as evidências no PDF original.

- [Especificação de requisitos v1.2](docs/requisitos_orientador_academico_v1_2.docx)
- [Escopo e critérios de aceite](docs/escopo.md)

## Executar localmente

Requer Docker Engine e Docker Compose. Em Ubuntu Server, reserve 50 GB livres. O perfil semântico baixa modelos ONNX no primeiro uso.

```sh
git clone https://github.com/lucasanso/thesys.git
cd thesys
cp .env.example .env
chmod 600 .env
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Substitua o valor de `THESYS_USERS` pelo token gerado. O valor é um objeto JSON que associa cada usuário ao seu token. Guarde o token para entrar pela interface. Para rotacionar, altere o token e recrie API e worker. Cadastre um usuário por pessoa se precisar testar isolamento.

Preencha `LLM_BASE_URL` com o endpoint HTTPS compatível com Chat Completions, por exemplo no formato `https://provedor-autorizado.example/v1`, e configure `LLM_MODEL`, `LLM_API_KEY`, `LLM_BUDGET_USD` e as tarifas de entrada e saída em dólares por milhão de tokens. Confirme o suporte a `max_completion_tokens` e à contabilização de tokens. O modo padrão usa JSON Schema estrito. Para provedores com outro contrato, ajuste o modo de resposta e teste a conexão em **Configurações**. [Configuração e diagnóstico da auditoria](docs/diagnostico-auditoria.md) O orçamento é cumulativo e inclui reservas conservadoras quando o provedor pode ter processado uma solicitação sem retornar o uso. Use chaves e orçamento separados para testes e produção.

```sh
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/api/health
```

Abra `http://127.0.0.1:8080`, entre com o token e crie um projeto.

### Liberar um teste pelo Codespaces

1. Atualize o Codespace para a branch que contém a versão a testar. Gere um token próprio para o pesquisador com `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Adicione o pesquisador e o token ao JSON `THESYS_USERS` do `.env` em uma nova entrada e preserve as demais. Use um nome distinto para cada pesquisador.
2. Rode `docker compose up -d --build --wait` e confira `curl -fsS http://127.0.0.1:8080/api/health`. Para testar os recursos de IA, configure também o modelo, a chave, o orçamento e as tarifas no `.env`.
3. Em **Ports**, encaminhe a porta **8080** e copie seu endereço HTTPS. Para um pesquisador externo acessar o endereço diretamente, selecione **Public** em **Port Visibility**, se a política do Codespace permitir. O Thesys continua exigindo o token de acesso. [Documentação do GitHub Codespaces](https://docs.github.com/en/codespaces/developing-in-a-codespace/forwarding-ports-in-your-codespace)
4. Envie o endereço e o token individual em particular. O pesquisador abre a URL no navegador, entra e cria o próprio projeto. O endereço funciona enquanto o Codespace estiver ativo. Ao encerrar o teste, volte a porta para **Private** e remova a entrada do pesquisador do `.env` antes de recriar os serviços.

Em **Configurações**, escolha o tema **Claro**, **Escuro** ou **Sistema**. Em **Atalhos da barra lateral**, arraste os atalhos ou mova-os pelas setas. As preferências ficam salvas no navegador.

## Imagens publicadas no GitHub

O GitHub Actions testa o backend com Qdrant, constrói os contêineres de produção e verifica os fluxos de pesquisa, o layout e a acessibilidade no navegador. Cada atualização validada da `main` publica `ghcr.io/lucasanso/thesys-backend` e `ghcr.io/lucasanso/thesys-web` com a tag `sha-<commit>` e promove a revisão atual para a tag `main`.

Com o `.env` já configurado para Docker, use as imagens publicadas na mesma pasta da instalação. Caso o registro exija autenticação, entre no GHCR com uma conta que tenha acesso aos pacotes.

```sh
docker compose -f compose.yaml -f deploy/compose.registry.yaml pull
docker compose -f compose.yaml -f deploy/compose.registry.yaml up -d --no-build --wait
```

Para usar uma revisão específica nos dois serviços, exporte `THESYS_IMAGE_TAG=sha-<commit-completo>` antes dos comandos. A publicação termina no registro, de onde o operador atualiza cada instalação com o Compose.

### Importar a biblioteca para o RAG

1. Abra **Biblioteca → Importar PDFs**. Em **Tipo de documento**, selecione **Artigos científicos**, escolha até 200 PDFs por lote e clique em **Importar PDFs**. O limite padrão é 25 MB por arquivo. O navegador divide o lote em requisições menores e tenta partes menores quando o intermediário retorna HTTP 413. O projeto aceita um lote por vez e libera a próxima importação quando os PDFs pendentes terminarem, inclusive os que terminarem com falha. Uma cópia idêntica a um PDF do mesmo projeto é identificada pelo conteúdo do arquivo, mesmo com outro nome ou tipo de documento.
2. Aguarde o estado **Disponível**. Com `QDRANT_URL=http://qdrant:6333`, o worker extrai o texto dos artigos, divide por página e seção, calcula os embeddings localmente e grava os vetores no Qdrant. No primeiro uso, o ambiente baixa os pesos do modelo. A indexação dos artigos funciona sem chave de API de LLM. O processamento em lote usa espaço temporário em disco proporcional ao tamanho dos arquivos.
3. Use **Cancelar** ao lado de um PDF na fila ou em processamento. O Thesys mantém o arquivo e **Reprocessar** o coloca de volta na fila. Confira os metadados extraídos e ajuste título, autores, ano ou DOI quando necessário. Páginas digitalizadas ficam marcadas para revisão. Abra o **Chat** e faça uma pergunta sobre um artigo para conferir a página de uma evidência recuperada.

Use **Análise profunda** para enviar o material a verificar. Os artigos disponíveis na biblioteca compõem a base de evidências. Em **Auditorias**, consulte análises anteriores e aplique os filtros de tese, artigo, português ou inglês ao material analisado.

Na Biblioteca, **Pesquisar artigo ou tese** vem antes dos filtros e aceita partes do título ou do nome do arquivo. Combine a busca com os filtros de tipo, idioma e situação do processamento. Quando todos os PDFs enviados forem duplicados, a Biblioteca informa que eles já estão cadastrados.

### Comparar versões e conferir referências

- Em **Biblioteca**, use **Comparar versões** quando houver duas teses extraídas. A comparação local mostra parágrafos alterados, incluídos, excluídos e deslocados. Abra as páginas dos PDFs pelos links de cada alteração ou exporte o resultado em JSON. Espaçamento e quebras de linha são normalizados para o alinhamento. Páginas com extração marcada para revisão exigem ajustar o intervalo ou usar uma transcrição conferida.
- Na **Biblioteca**, abra **Consultar DOI no Crossref** em um artigo com DOI e confirme a consulta. O servidor envia apenas o DOI e mostra título, autores e ano registrados ao lado da informação local. Atualize os metadados manualmente depois de conferir a comparação.
- No relatório, confira as citações localizadas, ambíguas ou sem correspondência na biblioteca e abra os artigos usados como evidência.

### Analisar padrões de escrita

O relatório da **Análise profunda** apresenta sinais estilísticos e um índice por trecho. O percentual fica disponível quando o operador instala uma calibração validada e o pesquisador confirma que o material é comparável. [Método e configuração](docs/analise-de-estilo.md)

### Consultar documentos no chat

Abra **Material para análise** no chat para colar um trecho ou anexar um PDF ou DOCX. Cada material permanece ativo na conversa até ser removido. Colagens acima do limite do campo de pergunta são encaminhadas ao painel de material.

Faça perguntas, peça trechos, referências, comparações ou sugestões de texto em linguagem natural. O chat usa os artigos e as teses indexados na Biblioteca para fundamentar as respostas. O material enviado pode ser o objeto da revisão. Os marcadores da resposta abrem a passagem da Biblioteca ou apontam para o trecho do material analisado. Uma revisão exclusivamente de forma informa quando o conteúdo não foi conferido.

No **Chat**, faça perguntas, peça sugestões ou trabalhe em rascunhos. Para perguntas sobre artigos, abra os links em **Documentos encontrados**. Cada mensagem e cada fonte colada no chat aceita até 3.000 caracteres. O campo de mensagem é limpo ao enviar e **Fontes** fecha após uma importação aceita.

### Análise profunda

Abra **Análise profunda** abaixo de **Chat**. Envie um PDF, DOCX ou texto colado, classifique o material e use **Iniciar análise**. O idioma pode ser identificado automaticamente ou selecionado. O Thesys busca evidências nos artigos da biblioteca. Se uma página exigir revisão de extração, use uma versão com texto extraível ou cole a transcrição.

O Thesys percorre o texto extraído em blocos, extrai afirmações e seleciona trechos pertinentes dos artigos. Com Qdrant e um modelo de embeddings multilíngue, um trecho em português pode recuperar evidências em inglês. O modelo de linguagem recebe as evidências originais e as citações preservam o idioma da fonte. O relatório mostra cobertura, classificação, justificativa, confiança heurística, sinais de escrita e uso do modelo. Consulte os relatórios em **Auditorias** e exporte em CSV ou JSON. Ao alternar entre abas do Thesys no mesmo projeto, o formulário mantém o rascunho e os arquivos selecionados enquanto a página permanece aberta.

O modelo indica de quais trechos numerados cada afirmação veio. O Thesys usa esses IDs para recuperar a página e o texto literal. Se nenhuma afirmação puder ser localizada em um trecho da Análise profunda, o Thesys pode verificar o trecho original diretamente, desde que a extração do PDF não esteja marcada para revisão. Se uma análise concluída tiver trechos pendentes de localização, use **Reprocessar trechos sem localização** no relatório. O Thesys cria outro relatório com o mesmo material e reaproveita as outras partes da análise.

Em cada avaliação, use **Ver texto original analisado** para comparar a redação da tese com a citação do artigo. Quando disponível, o escopo da evidência indica se população, medida e condições são comparáveis. O CSV leva o texto original e o escopo junto com a classificação.

A verificação também inclui afirmações sem marcador bibliográfico. O relatório indica se a origem foi uma citação explícita, uma citação herdada, uma menção autoral, uma fonte inferida pela busca ou se ficou sem atribuição. Use **Filtrar por origem da fonte** para conferir cada grupo. Uma fonte inferida é uma evidência encontrada na biblioteca. O **PDF anotado** acrescenta a origem e a justificativa ao material original em PDF. O relatório e as exportações CSV, JSON, PDF e DOCX também registram a origem.

O Thesys pode herdar um marcador anterior no mesmo parágrafo ou do parágrafo anterior quando o texto começa com uma retomada como “Esses autores” ou “The authors”. Em subseções identificadas por título, uma fonte única no primeiro parágrafo pode ser herdada pelos três parágrafos seguintes. Ajuste esse limite em **Opções de verificação** ou pelo campo `citation_inheritance_paragraphs` na API. O valor zero desativa a herança pelo início da subseção. A opção **Verificar somente afirmações com citação explícita ou herdada** limita a execução a essas duas origens.

O índice de fidelidade usa os vereditos conclusivos das fontes citadas. O relatório também apresenta cobertura de verificação, taxa de atribuição e índices por origem. A busca por fonte provável exige evidência verificável, pontuação mínima e margem para o segundo artigo. Configure `RAG_RERANK_MIN` (padrão 0,65) e `RAG_RERANK_MARGIN` (0,15) para o reranqueador, ou `RAG_LEXICAL_MIN` (0,55) e `RAG_LEXICAL_MARGIN` (0,15) quando a busca usa apenas pontuação lexical. A biblioteca pode sugerir fontes para uma afirmação sem atribuição.

A conferência bibliográfica registra quais entradas têm PDF identificado. Em PDFs com texto extraível, o Thesys procura chamadas sobrescritas e notas de rodapé numeradas. As tabelas com legenda identificada enriquecem o índice de busca, e as evidências continuam ancoradas no texto original. Para recalcular a estrutura dos PDFs existentes, pare o worker e execute `python -m thesys.reindex --refresh-layout --rechunk` com a configuração do ambiente. Use `--project` para limitar a operação a um projeto.

A recuperação combina os resultados vetoriais com os termos informativos da afirmação. Na análise profunda, passagens longas são divididas em janelas menores com posição e página preservadas. O reranqueador local, quando configurado, seleciona as janelas mais pertinentes. A classificação confere separadamente se população, medida, unidade e condições são comparáveis. Para percentuais pontuais no mesmo escopo, o Thesys também compara os números da afirmação e da evidência literal. Uma diferença metodológica, uma referência ainda indisponível ou uma divergência entre duas leituras pode resultar em **indeterminada**, com as citações verificáveis disponíveis para revisão.

Em **Seções da tese**, importe ou abra um PDF e associe intervalos de páginas a seções editáveis. Use números da página física, por exemplo `1–12, 21–24`. O mapa indica as páginas atribuídas e permite selecionar uma seção. Salve a distribuição para voltar depois ou use **Analisar seção selecionada** para gerar o relatório dessa seção. Ao filtrar por **Teses** em **Auditorias**, aparece o filtro de seção. As sugestões seguem a divisão em elementos pré-textuais, textuais e pós-textuais. [Diretrizes da USP, 5ª edição](https://doi.org/10.11606/9786598386221)

Nas análises e nas auditorias, **Risco de plágio** sinaliza coincidências de 15 palavras consecutivas com artigos indexados no projeto e abre a página da evidência. Coincidências entre aspas recebem uma indicação própria. A atribuição e o contexto exigem conferência do pesquisador.

**Novo chat** arquiva a conversa atual. Abra **Conversas anteriores** para consultar as mensagens e as fontes enquanto estiverem disponíveis. Após 30 dias do arquivamento, o servidor expurga mensagens, anexos, cache e vetores da conversa no armazenamento ativo. A exclusão de vetores é repetida quando o Qdrant volta a responder. Aplique o mesmo prazo a cópias de conversas mantidas em backups externos.

No seletor do chat, **Buscar trechos** localiza passagens citáveis e **Listar referências** reúne título, autores, ano e DOI quando esses dados estiverem cadastrados. Essas ferramentas usam a busca local e dispensam chamadas ao modelo. **Sintetizar evidências** e **Comparar fontes** usam o modelo com consentimento e partem dos trechos recuperados.

Em **Configurações → Excluir projeto**, digite novamente o token usado para entrar e confirme. A exclusão remove os documentos, as conversas e as auditorias do armazenamento ativo.

### Controlar o custo do modelo

O Thesys registra o consumo efetivo informado pelo provedor. O orçamento reserva capacidade antes de iniciar cada chamada e distingue consumo registrado de solicitações sem confirmação. A retomada reaproveita as afirmações já extraídas e os julgamentos gravados. Em reexecuções idênticas, o cache reutiliza extrações e respostas validadas dentro do mesmo projeto. Mudanças em texto, evidências, provedor ou modelo invalidam as entradas correspondentes. Se o provedor atualizar um modelo sob o mesmo identificador, altere `LLM_MODEL_REVISION` em `.env`. Para escolher um modelo mais econômico, compare a qualidade e o custo no mesmo [benchmark](docs/benchmark.md).

### Busca semântica

O Compose usa FTS5/BM25, Qdrant, BGE-M3 quantizado em ONNX e BGE Reranker v2 M3 quantizado. Os modelos operam localmente, com lotes pequenos. Com `NLI_MODEL` definido, o worker também usa um modelo multilíngue de inferência textual (mDeBERTa XNLI, cerca de 1,1 GB em disco e 2 GB de RAM), que lê cada par afirmação e frase da fonte e indica confirmação ou contradição. Ele aponta ao modelo de linguagem as frases mais relevantes, confere a evidência citada como segunda leitura independente e nunca decide o veredito sozinho. Deixe `NLI_MODEL` vazio em máquinas com menos memória. Em uma máquina sem memória suficiente, defina `EMBEDDING_MODEL=intfloat/multilingual-e5-small` ou deixe `QDRANT_URL` e `RERANKER_MODEL` vazios para operar em modo lexical. Ao mudar o modelo de embeddings ou restaurar apenas o volume `data`, reconstrua o índice a partir dos trechos já persistidos:

```sh
docker compose stop worker
docker compose run --rm --no-deps worker python -m thesys.reindex
docker compose up -d api worker
```

O Qdrant precisa estar em execução. A reconstrução mantém os identificadores dos trechos e a associação às páginas dos PDFs. O chat pode usar BM25 durante falhas de recuperação semântica. A auditoria pausa e guarda o progresso quando a recuperação configurada falha.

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

### Testar a interface

Com uma instância de teste rodando na porta 8080, os comandos abaixo exercitam os temas claro e escuro em oito tamanhos de tela. O teste intercepta as chamadas à API e usa documentos sintéticos.

```sh
pip install playwright==1.66.0 PyMuPDF==2.2
python -m playwright install chromium firefox
python backend/tests/check_ui_layout.py --url http://127.0.0.1:8080/
python backend/tests/check_ui_layout.py --url http://127.0.0.1:8080/ --firefox
```

Para testar o fluxo completo com API e worker, exporte `THESYS_TEST_APP_TOKEN` com o token de um usuário de teste. O roteiro cria e exclui um projeto sintético desse usuário.

```sh
python backend/tests/check_research_workflow.py --url http://127.0.0.1:8080/ --artifacts /tmp/thesys-workflow
```

### Usar OCR local com GPU AMD

O perfil Docker Compose para AMD RDNA 4 em Linux lê diretamente o texto legível do PDF e usa a GPU para recuperar texto de páginas digitalizadas. A extração, a indexação e os embeddings continuam locais. [Instalação, teste e operação do OCR AMD](docs/ocr-amd.md)

## Operação e privacidade

- O Nginx é a única porta publicada pelo Compose e só escuta no loopback. Para acesso remoto, configure HTTPS com autenticação via Tailscale ou infraestrutura institucional. SQLite e Qdrant ficam na rede privada do Compose.
- Autorize o provedor antes de habilitar o envio. O consentimento começa desativado e é aplicado a cada chamada. O backend envia recortes e remove padrões de e-mail e CPF. Avalie também a necessidade de anonimizar os arquivos na origem.
- Programe backup diário criptografado do volume `data`. Para consistência entre originais e SQLite, pare `api` e `worker` durante a cópia, preserve todos os arquivos SQLite do volume e reinicie os serviços. Faça o mesmo com o Qdrant se guardar o volume `vectors`. Guarde o backup em armazenamento restrito, defina expiração e teste a restauração em volumes separados. A exclusão no app afeta o armazenamento ativo. As cópias seguem a retenção definida pelo operador e os trechos enviados seguem a política do provedor.
- Monitore espaço em disco, memória, fila, uso reportado e erros em `docker compose logs`. Os eventos do worker registram IDs e tipos de falha sem imprimir os textos. O relatório mostra tokens e custo contabilizados.
- Artigos digitalizados são encaminhados a OCR quando ativado e permanecem marcados para revisão. Seções e referências de PDFs têm extração heurística. Estruturas complexas e tabelas precisam de conferência no original. O visualizador destaca o intervalo original quando a posição do texto pode ser confirmada na página do PDF. Configure GROBID_URL para enriquecer metadados e referências com um serviço GROBID na rede local, usando o hostname grobid no Compose. O serviço é opcional porque requer memória adicional. O texto e as páginas usados como evidência vêm da extração local do PDF.
- A suíte funcional inclui cenários com provedor simulado, Qdrant real e um teste separado de navegador com modelo real local. Há um ensaio de restauração com dados sintéticos. A homologação com o corpus anotado, o provedor de produção e as medições no notebook de implantação continua necessária. Até essa validação, use o sistema para revisão assistida.

O [roteiro de benchmark](docs/benchmark.md) descreve como medir recuperação e classificação com uma amostra anotada local.
O [teste de auditoria com um modelo real](docs/validacao-e2e.md) cobre o fluxo de upload, classificação e exportação no navegador.

### Testar a indexação vetorial

O teste vetorial é opcional na suíte e usa modelos ONNX locais. Aponte-o para uma instância Qdrant separada, reservada para testes. Ele importa um PDF, confere a dimensão de 1.024 posições e verifica se o chat encontra a evidência mesmo sem correspondência lexical.

```sh
pip install -r backend/requirements-semantic.txt
THESYS_TEST_QDRANT_URL=http://127.0.0.1:6333 PYTHONPATH=backend \
  pytest -q backend/tests/test_vector_pipeline.py
```

### Diagnóstico do índice

`python -m thesys.index_check [--project ID] [--audit ID]` confere, artigo por artigo, páginas, trechos, índice lexical e vetores no Qdrant, e testa a busca vetorial pelo próprio texto de alguns trechos. Com `--audit`, resume os resultados sem evidência da análise. Se apontar artigos indexados só até as primeiras páginas, pare o worker e rode `python -m thesys.reindex --rechunk`.

### Logs e relatório de execução

O worker grava um log persistente em `$THESYS_DATA/logs/thesys.jsonl` (JSON por linha, rotação a cada 20 MB, 5 arquivos), com o id da análise ou do documento em cada linha e o traceback das falhas. Para gerar um relatório de diagnóstico de uma análise (resultados, motivos, falhas de extração, chamadas ao modelo, tempos e erros do log):

```bash
docker compose exec worker python -m thesys.run_report --list
docker compose exec worker python -m thesys.run_report --latest
```

O relatório também fica em `$THESYS_DATA/reports/<id>.md`. Ele não inclui chaves nem o endereço do provedor; inclui trechos curtos das afirmações.

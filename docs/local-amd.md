# Rodar o Thesys localmente com Radeon RDNA 4

Neste perfil, a LLM continua num provedor externo, como a Maritaca, e o resto roda na sua máquina com a GPU AMD: OCR, embeddings, reranker, Qdrant e banco.

**Requisitos:**
- Linux `x86_64`, ou Windows com WSL2.
- Radeon RDNA 4 (`gfx1200` ou `gfx1201`) com driver compatível com ROCm 7.2.
- Docker Engine com Compose.
- 30 GB livres em disco para as imagens ROCm.

## 1. Levar os dados do ambiente atual

Copie três itens para a pasta do repositório na máquina local:
- `backup/thesys-data-local.tgz`: banco, PDFs, metadados e trechos;
- `backup/thesys-vectors-local.tgz`: o índice vetorial;
- o `.env`, com as chaves da LLM.

Nunca coloque esses arquivos no git.

Para restaurar nos volumes do projeto `thesys-amd`, rode:

```sh
for v in data vectors; do
  docker volume create "thesys-amd_$v"
  docker run --rm -v "thesys-amd_$v:/v" -v "$PWD/backup:/b:ro" alpine \
    sh -c "cd /v && tar xzf /b/thesys-$v-local.tgz && chown -R 10001:10001 /v"
done
```

Não chame `chown` no volume `vectors` se o Qdrant reclamar de permissão. Ele roda como root na imagem oficial.

## 2. Selecionar a GPU e subir

```sh
ls -l /dev/kfd /dev/dri/renderD*
export THESYS_AMD_RENDER_NODE=/dev/dri/renderD128
export THESYS_AMD_KFD_GID="$(stat -c '%g' /dev/kfd)"
export THESYS_AMD_RENDER_GID="$(stat -c '%g' "$THESYS_AMD_RENDER_NODE")"
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml up -d --build --wait --wait-timeout 600
```

A interface abre em `http://127.0.0.1:8080`.

## 3. Conferir que a GPU está em uso

```sh
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml exec -T worker python -m thesys.gpu_smoke
```

A saída precisa trazer `MIGraphXExecutionProvider` entre os "Selecionados" e terminar com "GPU em uso".

Para comparar, no ambiente de 4 CPUs sem GPU, 64 passagens levaram 35 s no embedding e 45 s no reranker.

Se a GPU não for usada, o worker continua funcionando na CPU. Nesse caso, confira:
- o driver ROCm, com `rocminfo`;
- os GIDs exportados no passo 2;
- se a imagem construiu com `onnxruntime-migraphx`. A versão e os provedores aparecem no fim do `pip install` do build.

Se o PyPI não tiver uma versão compatível desse pacote, instale a roda da AMD em `https://repo.radeon.com/rocm/manylinux/` correspondente à sua versão do ROCm.

## 4. Terminar a reindexação

O índice veio com cerca de 7.200 de 8.950 trechos. A reindexação retoma do ponto em que parou e pula os artigos já completos. Ela exige o worker parado:

```sh
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml stop worker
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml run --rm --no-deps worker \
  python -m thesys.reindex --rechunk --project <ID do projeto>
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml up -d worker
```

O ID do projeto aparece na URL da interface. Depois, rode a verificação do índice:

```sh
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml exec -T api python -m thesys.index_check
```

## Notas

- `MODEL_THREADS` define quantas threads de CPU os modelos usam quando não há GPU. O padrão é usar todas as CPUs.
- A LLM é configurada pelas variáveis `LLM_*` do `.env`. Por exemplo, `LLM_MODEL` para o julgamento e `LLM_CLAIMS_MODEL` para a extração, que é mais barata.

## Windows 10/11 com Docker Desktop (WSL2)

No WSL2 a GPU chega como `/dev/dxg`, sem `/dev/kfd` nem `/dev/dri`, então o `compose.amd.yaml` não sobe. Use o `compose.wsl.yaml`, que instala o `librocdxg` da AMD nas imagens e liga `HSA_ENABLE_DXG_DETECTION=1`.

1. Dê memória à VM do Docker. Crie `%USERPROFILE%\.wslconfig` com o conteúdo abaixo e rode `wsl --shutdown`:

   ```ini
   [wsl2]
   memory=24GB
   swap=8GB
   ```

   Com o padrão de ~16 GB, o worker e a API são mortos por falta de memória (OOM) quando os modelos estão carregados.
2. Construa as imagens base e suba:

   ```bash
   cd backend
   docker build -t thesys-worker-rocm -f Dockerfile.worker-rocm .
   docker build -t thesys-ocr-rocm -f Dockerfile.ocr-rocm .
   cd ..
   docker compose -p thesys-amd -f compose.yaml -f compose.wsl.yaml up -d --build --wait
   ```

3. Confira a GPU: `docker compose -p thesys-amd -f compose.yaml -f compose.wsl.yaml exec worker python -m thesys.gpu_smoke`.

O que o perfil faz e por quê:

- **Modelos fp16.** Com os ONNX int8, o MIGraphX roda praticamente na CPU (17,8 s contra 21 s por lote). Com fp16, um lote de 8×512 leva 0,05 s. Outro arquivo de embedding grava numa coleção própria do Qdrant, então a primeira subida exige `python -m thesys.reindex`.
- **Formato fixo.** O MIGraphX compila o modelo a cada formato de entrada novo, de 3 a 17 min cada. `FixedShapeSession` completa toda chamada até 8×1.024 tokens (embedding e reranker) e 8×320 (NLI). O cache fica em `/srv/models/migraphx`, então a compilação só acontece uma vez.
- **Limite de 1.024 tokens.** Um lote de 8×1.536 é cerca de 80× mais lento que um de 8×1.024 nessa GPU. Os 3,6% de textos maiores mantêm o trecho inteiro e perdem só o contexto (`fit_token_budget`).
- **Pré-aquecimento.** O worker roda os três modelos na subida até todos responderem em menos de 1,5 s, o que leva cerca de 110 s. Na primeira rodada, cada modelo recarrega o programa compilado da GPU uma vez. A API não pré-aquece, porque só gera o vetor da consulta e estouraria o limite de memória.
- **Chat em até ~10 s.** O chat usa `LLM_CHAT_MODEL=sabiazinho-4`, sem raciocínio. O julgamento da análise profunda continua no `LLM_MODEL`.
- **Vazão da Maritaca.** `LLM_RPM`, `LLM_CONCURRENCY` e `LLM_CONCURRENCY_MAX` estão ajustados para o tier de 1.000 req/min. O limitador (`rate_limit.py`) reduz a concorrência pela metade a cada HTTP 429 e volta a subir sozinho.

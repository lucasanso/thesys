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

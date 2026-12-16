# OCR local com AMD RDNA 4

O Compose roda o EasyOCR em português e inglês com PyTorch e ROCm. Páginas com texto legível suficiente mantêm a extração direta pelo PyMuPDF. Páginas com menos de 40 caracteres sem espaços ou com uma camada de texto corrompida são rasterizadas no worker e enviadas como PNG ao serviço privado de OCR. O PDF original, a chave de API e o conteúdo de outros documentos ficam fora desse serviço.

O worker grava o texto extraído com o número da página física. A Biblioteca mostra quantas páginas receberam texto do OCR AMD. Páginas com texto insuficiente ou confiança média do reconhecimento abaixo de 0,65 ficam marcadas para revisão. Confira números, tabelas e citações no PDF original. Se o serviço GPU estiver indisponível, a fila informa o erro do documento e permite reprocessar após a recuperação.

Os embeddings e a busca continuam locais com FastEmbed e Qdrant. O perfil preserva as frases originais em vez de pedir ao LLM uma segunda chamada de reescrita. A API pode ler os trechos e as evidências, selecionar afirmações e decidir a classificação quando uma análise ou pergunta é solicitada e o projeto tem consentimento. A importação de PDFs funciona com as variáveis `LLM_*` vazias.

## Ativar na máquina com GPU

Use Docker Engine e Compose em Linux `x86_64` com uma Radeon RDNA 4 (`gfx1200` ou `gfx1201`) e driver AMD compatível com ROCm 7.2.4. A configuração usa `/dev/kfd` e um dispositivo `/dev/dri/renderD*`. Reserve pelo menos 30 GB livres para baixar, descompactar e construir a imagem ROCm. A imagem base tem aproximadamente 10 GB de download. [Compatibilidade da AMD](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/)

Dentro do repositório, atualize a branch e prepare o `.env` com o token de acesso. O comando `cp -n` preserva um `.env` já existente.

```sh
git fetch origin
git switch dev-local
git pull --ff-only
cp -n .env.example .env
```

Liste os dispositivos. Se houver mais de uma GPU, selecione o `renderD*` da Radeon RDNA 4. O exemplo usa `renderD128`.

```sh
ls -l /dev/kfd /dev/dri/by-path /dev/dri/renderD*
export THESYS_AMD_RENDER_NODE=/dev/dri/renderD128
export THESYS_AMD_KFD_GID="$(stat -c '%g' /dev/kfd)"
export THESYS_AMD_RENDER_GID="$(stat -c '%g' "$THESYS_AMD_RENDER_NODE")"
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml up -d --build --wait --wait-timeout 180
```

O projeto `thesys-amd` usa volumes próprios. Libere a porta 8080 se outra instância do Thesys estiver em execução nessa porta. A interface abre em `http://127.0.0.1:8080`. O serviço OCR só recebe conexões da rede interna do Compose.

O download dos modelos de OCR acontece na construção da imagem. O serviço valida a arquitetura, executa uma operação na GPU e carrega os modelos antes de ficar saudável. Rode o teste abaixo para reconhecer uma imagem sintética e conferir texto e número em uma chamada de OCR real.

```sh
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml exec -T ocr-rocm python -m thesys.ocr_rocm_smoke
```

Depois, importe um PDF digitalizado pela Biblioteca. Confira o indicador **OCR AMD**, abra a página e veja se o chat consegue recuperar um trecho com texto suficiente. PDFs digitalizados longos podem levar vários minutos. A Biblioteca continua mostrando a fila mesmo após sair da tela de análise. Selecione o documento já importado quando a extração terminar.

Para diagnosticar falhas de inicialização ou de leitura da GPU, consulte os logs do OCR e do worker.

```sh
docker compose -p thesys-amd -f compose.yaml -f compose.amd.yaml logs --tail 100 ocr-rocm worker
```

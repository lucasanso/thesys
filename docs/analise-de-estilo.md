# Análise de estilo

Abra **Ferramentas → Análise de estilo** no projeto e cole um texto ou selecione até dez páginas de um documento da biblioteca. O servidor analisa os trechos localmente e mostra as métricas de cada um. A ferramenta não envia texto a uma API de LLM e não registra os trechos colados no banco. Páginas cuja extração está marcada para revisão e trechos com menos de 120 palavras ou cinco frases ficam sem pontuação.

O índice de 0 a 100 combina regularidade do comprimento das frases, repetição de aberturas, proporção de conectores usuais e repetição de sequências de três palavras. Um índice alto indica maior presença desses padrões. Escrita acadêmica padronizada, revisão editorial, traduções e diferenças de área produzem os mesmos sinais. Use o resultado como apoio à revisão humana.

## Calibrar estimativas percentuais

Reúna trechos acadêmicos em português com procedência conhecida, limitados ao perfil da aplicação. Separe textos humanos e textos gerados por IA. Inclua a diversidade de áreas, gêneros, modelos e intervenções editoriais que serão avaliados. Mantenha textos mistos separados durante a primeira calibração, que usa dois rótulos. Use um identificador de grupo por origem, como a tese, autor ou conjunto produzido pelo mesmo modelo e prompt. Um grupo inteiro deve pertencer a uma só partição.

Organize os dados em JSONL com os campos `label` (`humano` ou `ia`), `split` (`calibracao` ou `validacao`), `group` e `text`. Cada trecho deve ter entre 120 e 320 palavras e pelo menos cinco frases. Cada partição precisa de 30 trechos de cada classe distribuídos por pelo menos cinco grupos por classe.

```sh
PYTHONPATH=backend python -m thesys.calibrate_style corpus.jsonl \
  --corpus 'Português acadêmico, área e gênero do corpus' \
  --out calibracao.json
```

O calibrador calcula a frequência do rótulo IA em cinco faixas do índice. Ele exige cobertura de pelo menos 70% e erro de Brier menor do que o de prever a frequência-base do corpus nos mesmos casos de validação. Faixas com menos de 20 exemplos ficam sem percentual. A estimativa usa suavização de Laplace e apresenta um intervalo de Wilson para a proporção observada na faixa. A estimativa se refere à amostra e depende das proporções e da representatividade dos dados usados. O intervalo descreve a incerteza amostral da faixa, sem capturar diferenças entre gêneros, autores ou novos modelos.

O padrão da instalação é exibir apenas o índice. Para instalar um artefato validado no Docker Compose, copie somente o JSON de calibração, que contém contagens e métricas agregadas:

```sh
docker compose exec -T api sh -c 'umask 077; cat > /srv/thesys/style-calibration.json' < calibracao.json
```

Defina `STYLE_CALIBRATION_PATH=/srv/thesys/style-calibration.json` no `.env` e recrie a API com `docker compose up -d api`. Na interface, confirme a correspondência do trecho com o perfil do corpus. Para executar fora do Compose, configure um caminho local legível pela API. Nenhum corpus está incluído na distribuição. Registre a origem dos rótulos e avalie erros por perfis e grupos antes de qualquer uso de impacto acadêmico.

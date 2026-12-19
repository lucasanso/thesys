# Plano de trabalho: da nota 8,7 à nota 10

Atualizado em 18/12/2026. Código de referência: `main` em `d2005f2`. Público: o agente (Codex) que continua o trabalho.

## 1. Objetivo

Qualquer trecho de artigo ou tese, de **qualquer área**, deve ser classificado pela análise profunda contra a biblioteca,
inclusive se tem ou não relação com ela. O chat responde, propõe artigos e propõe trechos, sempre com base na biblioteca.

Fora do escopo, por decisão do usuário: **modo de redação**. Não criar.

## 2. O que é "nota 10"

Não é 100% de acerto: o modelo varia entre rodadas e parte do gabarito é discutível. Nota 10 é cumprir as metas de
[requisitos-nota-10.md](requisitos-nota-10.md) numa prova inédita. A meta vale para o limite inferior do intervalo de 95%.

| Medida | Últimas duas provas inéditas (1.206 casos) | Última (589) | Meta |
|---|---:|---:|---:|
| Acerto | 88,2% (IC 95% 85,9 a 90,5) | 87,1% (83,0 a 90,7) | ≥ 92% |
| Macro-F1 | 0,728 | 0,729 | ≥ 0,90 |
| Precisão de "sustentada" | 0,969 | 0,969 | ≥ 0,97 |
| Precisão de "contraditória" | 0,927 | 0,935 | ≥ 0,95 |
| Indeterminadas | 3,0% | 3,6% | ≤ 3% |
| Artigo errado | 0,5% | 0,2% | ≤ 0,5% |
| Erro de calibração (ECE) | 0,094 | 0,084 | ≤ 0,05 |

- A nota 9 (90% de acerto) é a etapa intermediária.
- 617 dos 1.206 casos foram medidos com a versão v12 na segunda passagem, depois de vistos os erros da v11. Na primeira
  passagem, sem ajuste, aquela prova deu 88,0%.
- "Parcial" conta como certo quando o gabarito é "sustentada". Contando como erro, a última prova cai para 78,4%.
  Informe sempre os dois números.

Acerto por classe, nas duas provas: sem referência 95%, fonte não disponível 96%, contraditória 95%, sustentada 88%,
parcial 82%, **fora do escopo 59%**, **não sustentada 0%**. As duas últimas seguram o macro-F1.

## 3. Regras de trabalho

1. Parta de `origin/main`, em worktree e ramo novos.
2. Não pare, reinicie nem publique os contêineres `thesys-amd-*` sem o usuário autorizar: o pesquisador usa o site.
3. Medir exige a GPU e **para o worker do site**. Só meça quando o usuário disser que o site está livre. Uma medição por vez.
4. Não faça push para `main` sem perguntar: cada push publica imagens.
5. **Não ajuste o sistema olhando a prova que dará a nota.** Uma prova cujos erros foram lidos vira conjunto de
   desenvolvimento. Todas as atuais já viraram, inclusive a `nova6`.
6. Não crie regra para um artigo, autor ou frase específica. Toda regra precisa valer em qualquer área e ter teste.
7. Publique só se nenhum conjunto piorar além da variação normal. A Tese oscila entre 89,5% e 90,7% com entradas idênticas.
8. Não mostre chaves, o código de acesso nem o conteúdo do `.env`.
9. Orçamento de LLM autorizado para medições: US$ 150 no total; cerca de US$ 77 já usados.
10. O disco C: tem menos de 8 GB livres. Apague os PDFs de prova depois de importados.

## 4. Onde estão os erros

Soma de seis conjuntos com a versão atual: 3.261 casos, 337 erros.

| Tipo de caso | Erros | Resposta errada mais comum |
|---|---:|---|
| Generalização (a frase estende o resultado) | 83 de 580 | fora do escopo (37), indeterminada (31) |
| Obra fora da biblioteca | 47 de 733 | fora do escopo (32), parcial (10) |
| Frase de outra obra atribuída a esta | 38 de 114 | parcial (25) |
| Frase original do artigo | 35 de 251 | fora do escopo (16), indeterminada (9) |
| Ruído de PDF | 31 de 193 | indeterminada (11), fora do escopo (10), contraditória (9) |
| Paráfrase | 26 de 209 | fora do escopo (15) |
| Correlação virando causa | 23 de 23 | parcial (11), sustentada (7) |
| Citação removida | 17 de 209 | sustentada (13) |
| Sentido invertido | 13 de 69 | fora do escopo (5) |
| Outros | 24 de 747 | – |

## 5. Tarefas, por ordem de prioridade

### T1. Artigos sem autor ou sem ano (causa confirmada)

**Problema.** Se a ficha está sem autor, a citação "(Vogel & Harendza, 2016)" não encontra um artigo que está na biblioteca.
Na última prova, duas fichas incompletas causaram 11 dos 76 erros, quase 2 pontos. **Na biblioteca real da Tese, 31 de 208
artigos estão sem autor e 30 sem ano.**

Exemplos: PMC5003143 (sem autor e sem ano), PMC6361583 (sem autor), PMC1779282 (autor gravado como "PEER REVIEWED"),
PMC6335805 (só o nome do grupo), PMC10316769 (ano 2022 no cadastro, 2023 na citação).

**Fazer.**
- Corrigir a extração em `pdf.py` e o complemento em `open_metadata.py`. Descobrir por que o complemento não preencheu essas
  fichas, mesmo com `OPEN_METADATA=1`.
- Recusar textos que não são nomes, como "PEER REVIEWED".
- Quando faltar autor, procurar o sobrenome citado no texto da primeira página. `judgment.citation_sources` já lê essa página,
  mas só quando a ficha tem autores; `citations.near_works` também ignora fichas sem autor.
- Para a Tese: primeiro listar os 31 artigos, depois simular o complemento numa cópia do banco, mostrar o antes e depois ao
  usuário e só então aplicar, com backup. Parte pode não ser artigo (leis, relatórios) e ter autor institucional.

**Pronto quando:** as fichas de artigo com autor, ano e título passam de 95% por campo, os cinco exemplos resolvem, e nenhuma
citação passa a apontar para obra errada.

### T2. Generalização classificada como "fora do escopo" ou "indeterminada"

**Problema.** Frases como "esse padrão poderia ser estendido a outras doenças" deveriam sair "parcial": a fonte confirma a
base e não trata da extensão. É o maior grupo: 83 erros, 26 deles na última prova.

**Hipóteses a verificar.** A frase remete a algo dito antes ("esse padrão", "tal distinção") e a busca fica sem assunto; a
leitura compara a população ampliada com a da fonte e conclui "população diferente"; a leitura de extensão não chega a rodar.

**Fazer.** Em `extension.py` e `deep_analysis.deep_cited`: separar a frase em base e extensão antes da busca; buscar só pela
base; usar a frase anterior da tese quando houver referência implícita; decidir "parcial" só com a base confirmada por trecho
literal. Se a base não for encontrada, manter a resposta atual.

**Pronto quando:** os erros deste grupo caem pela metade nos conjuntos conhecidos e "frase de outra obra" não piora. As duas
famílias puxam para lados opostos: meça sempre juntas.

### T3. Frase atribuída à obra errada sai "parcial"

**Problema.** 38 erros em 114. A fonte citada trata de tema vizinho e o sistema aceita como base confirmada. Exemplo: frase
sobre mitocôndria em túbulo renal, fonte que só define necroptose.

**Fazer.** Exigir que a base confirmada contenha o achado principal da frase (mesmo objeto, mesma relação, mesma medida), e não
só o tema. Conferir antes se o rótulo é justo: em vários casos a outra obra também apoia a frase.

**Pronto quando:** precisão de "fora do escopo" passa de 41% (última prova) para pelo menos 70%.

### T4. "Não sustentada" nunca é usada

**Problema.** O veredito não apareceu nenhuma vez em 3.261 casos. Só isso limita o macro-F1 a cerca de 0,86.

**Atenção: o gabarito também está ruim.** Muitos dos 23 casos não são afirmações, e sim comentários gerados pelo modelo ("O
termo 'induzidos por' sugere que…", "Interpretando a proposição em termos causais…").

**Fazer, nesta ordem.**
1. Corrigir o gerador (`eval/corpus/cases.py`): a saída deve ser uma afirmação causal direta, como "A elevação do lactato
   causa a piora dos desfechos". Descartar textos que comentam a frase. Gerar pelo menos 80 casos.
2. Na análise: se a frase afirma causa e a fonte só mostra associação, responder "não sustentada". Olhar `judgment.combine`,
   `judgment.audit_cited` e `deep_analysis.py` (perto da linha 225), que podem estar rebaixando esse veredito.

**Pronto quando:** pelo menos 70% de acerto nos casos novos, sem derrubar frases causais que a fonte realmente prova.

### T5. Frase correta respondida como "fora do escopo"

**Problema.** Frases originais e paráfrases que a fonte apoia, mas a busca não achou o trecho: 31 erros. Exemplo: "Anti-MLKL
nanobodies… bind to the 4HB domain (K D = 2.3 nM)", com PDF cheio de tabelas e legendas.

**Fazer.** Para cada caso, registrar se o trecho certo (a) não existe no texto extraído, (b) existe e não foi recuperado, ou
(c) foi recuperado e mal lido. Corrigir conforme a causa. Antes de responder "fora do escopo", fazer uma segunda busca com os
termos raros, siglas e números da frase.

**Pronto quando:** menos de 10 erros deste grupo nos seis conjuntos.

### T6. Ruído de PDF

**Problema.** Números de linha no meio da frase ("by compensated 46 general practitioners") viram dados e geram falsas
contradições. Também há falha de ordem de leitura em duas colunas e tabelas (`pdf.py`).

**Fazer.** Ampliar `extension.without_line_numbers` para os casos restantes. Um número só pode gerar "contraditória" se tiver
unidade ou substantivo contável ligado a ele nos dois textos.

**Pronto quando:** nenhuma falsa contradição nos 193 casos de ruído (hoje são 9) e a precisão de "contraditória" passa de 0,95.

### T7. Indeterminadas

**Problema.** Quase todas são "as leituras divergiram" entre duas respostas.

**Fazer.** Uma leitura final de desempate que receba as duas respostas e os trechos, e escolha com justificativa. Continuar
"indeterminada" se não houver trecho literal.

**Pronto quando:** no máximo 3%, sem perder precisão em "sustentada" e "contraditória".

### T8. Confiança mostrada ao usuário

Recalibrar a confiança (`deep_analysis.calibrate`, `decisor.py`) com os conjuntos conhecidos. Meta: ECE ≤ 0,05 em prova inédita.

### T9. Importação de PDF

- PDFs pesados falham por passar de 120 s de CPU (`pdf.py`, `RLIMIT_CPU`): PMC7526365, PMC8959063 e PMC5771690. Dar uma segunda
  tentativa sem o modelo de layout, com aviso ao usuário.
- PMC11964060 falhou com `InvalidURL`: um caractere de controle (`\x08`) foi parar num endereço. Limpar antes de consultar.

### T10. Chat

Última regressão conhecida: número certo em 62 de 86, artigo certo em 71 de 86, nenhuma resposta "indisponível".
- Meta: 90% nos dois, com 150 perguntas ou mais.
- Separar, em cada erro, se faltou o artigo, o trecho ou a leitura.
- `POST /projects/{id}/chat` **sem** `Prefer: respond-async` carrega os modelos dentro da API e estoura os 8 GB dela. O site
  usa o modo certo, mas a rota continua perigosa: fazer a API sempre enfileirar para o worker e esperar a resposta.

### T11. Opinião do pesquisador

Pedir ao usuário as respostas que o pesquisador achou erradas. Elas valem mais que casos gerados. Pedir também que ele rotule
uns 50 casos duvidosos de T2 e T3: se ele discordar do gabarito, corrija o gabarito e não o sistema.

## 6. Como medir

O material está em `C:/Users/Lucas/Desktop/thesys/eval/bench/provas` (fora do git). Os bancos das provas estão nos volumes
Docker `thesys-areas-db` e `thesys-areas-vectors`. **Não apague.**

| Conjunto | Projeto | Casos | Versão atual | Uso |
|---|---|---|---:|---|
| ajuste | `areas-ajuste` | `cases2-tuning.json` | 94,1% | desenvolvimento |
| validação | `areas-validacao` | `cases3-validation.json` | 92,1% | desenvolvimento |
| nova | `areas-nova` | `cases3-nova.json` | 91,1% | desenvolvimento |
| nova4 | `areas-nova4` | `cases4-nova4.json` | 86,9% | desenvolvimento |
| nova5 | `areas-nova5` | `cases5-nova5.json` | 89,3% | desenvolvimento |
| nova6 | `areas-nova6` | `cases6-nova6.json` | 87,1% | desenvolvimento a partir de agora |

Os resultados caso a caso da versão atual estão em `provas/out/`. Os cinco primeiros são da v12 e o `nova6` é da v13, que só
mudou o uso de memória do worker. `provas/v13` é a cópia do código atual (`backend` e `eval`).

Testes, sem GPU (podem rodar com o site no ar):

```bash
bash C:/Users/Lucas/Desktop/thesys/eval/bench/provas/run.sh <pasta-do-worktree> -m pytest -q -p no:cacheprovider backend/tests
```

Medição, **só com o site livre** (para o worker e religa no fim). Antes, copie `backend` e `eval` do seu ramo para `provas/v14`:

```bash
bash C:/Users/Lucas/Desktop/thesys/eval/bench/provas/medir.sh v14 areas-nova6 cases6-nova6.json nova6-v14.json
```

`bench/final4.py` mede a Tese e o conjunto externo; `stressrun.py` e `chatrun.py` medem o chat. Foram copiados da pasta
temporária e não foram testados no lugar novo: confira os caminhos antes de usar.

### Prova inédita

1. Escolha artigos fora de `works.json`, que lista as obras já usadas em cada conjunto, com pelo menos 9 por área. A última
   teve só 4 de educação.
2. Use `works6.py`, `fixcases6.py`, `ingest6.py`, `build6.sh` e `corpus6src/` como modelo para a `nova7`.
3. Congele o código, meça **uma vez** e informe a nota geral, por área, por classe, com intervalo e a versão estrita.
4. Para afirmar "≥ 92%" com segurança são necessários cerca de 1.400 casos: some duas ou três provas.

## 7. Ordem sugerida

1. T1 e T9: causa conhecida e ganho direto para o pesquisador.
2. T4, parte 1, e revisão dos rótulos de T3: sem gabarito justo não dá para saber se melhorou.
3. T2 com T3, medidas juntas.
4. T5, T6 e T7.
5. Prova inédita. Se passar de 90%, é a nota 9.
6. T8 e T10, e nova rodada sobre os erros até as metas da seção 2.

Ao fim de cada etapa, informe o que mudou, a medida antes e depois em **todos** os conjuntos, as regressões e o que não foi
verificado.

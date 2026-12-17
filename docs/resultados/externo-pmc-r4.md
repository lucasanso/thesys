# Benchmark externo (PMC, acesso aberto): rodadas ext-r1 a ext-r4

17/12/2026 · 69 artigos de acesso aberto (CC BY) do PubMed Central, 157 casos com gabarito conferido pelo NLI local (`eval/external/gen.py`), executor `eval/runner/run_cases.py`, métricas `thesys.case_metrics` com IC 95% por bootstrap de documento. Modelo julgador `sabia-4-thinking`, primeira leitura `sabiazinho-4` (cascata O-06).

| Rodada | Mudança | Acerto | IC 95% | macro-F1 | Indeterminadas | Erros de execução |
|---|---|---|---|---|---|---|
| ext-r1 | Linha de base (metadados sem ano) | 27,4% | — | 0,247 | 0,0% | 39 |
| ext-r2 | Metadados abertos: ano de 61 dos 69 artigos pelo OpenAlex | 43,3% | 39,2–48,6% | 0,442 | 2,5% | 72 (cascata sem esquema de escopo) |
| ext-r3 | Correção do esquema da primeira leitura barata | 84,1% | 76,7–91,2% | 0,799 | 6,4% | 0 |
| ext-r4 | Obra sem ano casa pelo autor quando é a única candidata (R-20) | 86,6% | 79,7–93,5% | 0,812 | 7,0% | 0 |
| ext-r5 | Autores e ano do registro aberto guardados ao lado dos do PDF; prioridade ao primeiro autor em «et al.»; título truncado aceito na busca | **91,1%** | 85,1–96,4% | 0,836 | 4,5% | 0 |
| ext-r6 | Nomes comparados por palavra inteira: «Lin» não casa com «Pu-lin», «Perez» não casa com «Pérez-Belmonte» | **93,0%** | 87,7–97,4% | 0,845 | 1,9% | 0 |

ext-r6: ajuste 93,6%, validação 91,7% (sem mudança: os erros corrigidos estavam no ajuste). Artigo errado 0,8%, indeterminadas 1,9% (meta 3% atingida).

**Sem sobreajuste (ext-r5):** as correções vieram só da leitura dos erros do lado de ajuste e são regras gerais de bibliografia. Ajuste 87,2% → 90,8%; validação, que não foi olhada, 85,4% → 91,7%. Artigo errado caiu de 6,1% para 2,6%. O portão de citações do CI continua passando.

ext-r4 por classe: «sustentada» 79,5%, «contraditória» 75,0%, citação removida 97,7%, sem fonte 100%. Precisão de «sustentada» 0,984 e de «contraditória» 1,000. Fontes inventadas: 0.

**Calibração (O-02).** O decisor treinado só no lado de ajuste (109 casos, 76 conclusivos) baixou o ECE no lado de validação (48 casos, divisão por documento) de 0,333 para 0,075. Pesos em `/srv/thesys/decisor-ext-r4.json` (`DECISOR_MODEL`).

**O que falta para a nota 10 neste conjunto:** indeterminadas (7% contra a meta de 3%), artigo errado (6,1% contra 0,5%) e tamanho da amostra: com 157 casos o limite inferior do intervalo não alcança 92% mesmo com acerto real alto (seção 2.1 de [requisitos-nota-10.md](../requisitos-nota-10.md)). O corpus R-01 a R-04 é o próximo passo.

**Limites:** um único tema (envelhecimento e músculo); os PDFs foram gerados a partir do texto dos artigos, sem o layout original; os casos foram gerados com um modelo da mesma família do julgador.

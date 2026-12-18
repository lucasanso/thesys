# Próximos passos (atualizado em 18/12/2026)

## 1. Resultado das correções P0/P1 e da regra de número trocado
Mesmos casos, mesmo índice e mesma configuração de modelos; macro-F1 com a fórmula corrigida em todas as colunas.

| Medida | Antes | P0 | Agora | Meta |
|---|---:|---:|---:|---:|
| Tese, acerto (997) | 82,0% | 86,4% | 88,0% | 92% |
| Tese, macro-F1 | 0,904 | 0,922 | 0,931 | 0,90 |
| Tese, indeterminadas | 8,8% | 5,1% | 4,7% | 3% |
| Tese, fonte atribuída a caso sem fonte | 2 | 4 | 1 | 0 |
| Externo, acerto (157) | 88,5% | 93,6% | 94,9% | 92% |
| Externo, macro-F1 | 0,944 | 0,968 | 0,976 | 0,90 |

- Em relação à P0, a Tese teve 29 correções e 13 regressões (IC 95% de +0,4 a +2,9 pontos). Os casos da Tese orientaram
  a regra de número trocado: o ganho nela não é uma validação independente.
- `macro_f1` contava respostas certas como falso positivo de outra classe; um sistema perfeito não chegava a 1.
- Página certa entre os 20 primeiros, dado o artigo citado: 218 de 221 (98,6%). Ficaram fora 70 dos 291 casos, porque a
  frase de origem não foi localizada no texto do PDF.
- Metadados na validação do corpus R-01: título 54/55, ano 54/55, primeiro autor 51/54.

## 2. Falta
- Reindexar a biblioteca (`python -m thesys.reindex`) para a limpeza dos trechos valer nos artigos já importados, e
  reextrair os artigos com capa do ResearchGate
- Indeterminadas da Tese até 3%; repetibilidade de 98% (duas rodadas sem cache)
- Chat: respostas incompletas (quadro da sarcopenia no Brasil, definição para leigos)
- Validação em casos inéditos: o limite inferior do IC 95% precisa passar das metas
- Apagar os 20 projetos "Corpus R-01" da lista (confundem: a Tese foi analisada num deles)

## 3. Corpus R-01
- 3.615 PDFs baixados em `eval/corpus/data/`; 20 projetos criados; 6 prontos e 33 pausados
- Importação real ficou lenta (~1 PDF/min) e travou a GPU uma vez: investigar antes de retomar
- Depois: `cases.py`, rodar ajuste, medir validação uma vez

## 4. Configuração atual
- Julgamento: S5-br-sp; extração: S5-nano (no `.env`; cópia do anterior no scratchpad, `env.bak`)
- Primeira leitura da Análise profunda e chat ainda em sabiazinho-4 (pergunta pendente: trocar por S5-nano?)

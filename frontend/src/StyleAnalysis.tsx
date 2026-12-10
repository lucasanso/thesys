import {useState} from 'react'

type Signal = {id: string; label: string; value: number}
type Excerpt = {
  page: number | null; excerpt: string; words: number; sentences: number
  score: number | null; signals: Signal[]; reason: string | null
  estimate: {percent: number; interval: [number, number]; samples: number} | null
}
export type StyleResult = {
  minimum_words: number; minimum_sentences: number
  calibration: {corpus: string; samples: number; coverage: number} | null; results: Excerpt[]
}
const number = new Intl.NumberFormat('pt-BR', {maximumFractionDigits: 1})

export function StyleResults({result}: {result: StyleResult}) {
  const [visible, setVisible] = useState(12)
  return <section className="panel" aria-label="Análise de estilo">
    <details>
      <summary>Sinais de escrita e estimativa estilística</summary>
      <div className="stack">
        <p>Os sinais descrevem padrões do texto. A estimativa percentual depende de um corpus calibrado e comparável.</p>
        {result.calibration && <p>Corpus de calibração {result.calibration.corpus} · {result.calibration.samples} trechos na validação</p>}
        {result.results.slice(0, visible).map((item, index) => <article className="finding" key={index}>
          <div className="finding-head"><strong>{item.page === null ? `Trecho ${index + 1}` : `Página ${item.page}`}</strong>
            <small>{item.words} palavras · {item.sentences} frases</small></div>
          {item.score === null ? <p>Amostra insuficiente para estimativa. O mínimo é {result.minimum_words} palavras e {result.minimum_sentences} frases.</p>
            : <>
              <p><strong>Índice estilístico {number.format(item.score)} de 100</strong></p>
              {item.estimate ? <p><strong>Estimativa para o rótulo IA no corpus {number.format(item.estimate.percent)}%</strong> · Faixa amostral de {number.format(item.estimate.interval[0])}% a {number.format(item.estimate.interval[1])}%.</p>
                : item.reason === 'perfil_nao_confirmado' ? <p>O percentual exige um material compatível com a calibração em português.</p>
                : item.reason === 'faixa_sem_amostra' ? <p>O corpus tem poucas amostras nesta faixa.</p> : null}
              <ul>{item.signals.map((signal) => <li key={signal.id}>{signal.label} · {signal.id === 'regularidade'
                ? number.format(signal.value) + ' de coeficiente de variação' : number.format(signal.value * 100) + '%'}</li>)}</ul>
            </>}
          {item.excerpt && <details><summary>Ver trecho</summary><blockquote>{item.excerpt}</blockquote></details>}
        </article>)}
        {visible < result.results.length && <button className="secondary" onClick={() => setVisible(visible + 12)}>Mostrar mais trechos</button>}
      </div>
    </details>
  </section>
}

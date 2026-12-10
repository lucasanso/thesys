import { useState, type FormEvent } from 'react'
import { ArrowUpRight, ScanText } from 'lucide-react'
import { json, type Document, type Source } from './client'

type Signal = {id: string; label: string; value: number}
type Excerpt = {
  page: number | null; start: number | null; excerpt: string; words: number; sentences: number
  score: number | null; signals: Signal[]; reason: string | null
  estimate: {percent: number; interval: [number, number]; samples: number} | null
}
type Result = {
  minimum_words: number; minimum_sentences: number
  calibration: {corpus: string; samples: number; coverage: number} | null; results: Excerpt[]
}
const number = new Intl.NumberFormat('pt-BR', {maximumFractionDigits: 1})

export function StyleAnalysis({projectId, token, documents, open}: {
  projectId: string; token: string; documents: Document[]; open: (source: Source) => void
}) {
  const available = documents.filter((document) => document.status === 'ready')
  const [mode, setMode] = useState<'text' | 'document'>('text')
  const [result, setResult] = useState<Result>()
  const [source, setSource] = useState<Document>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function analyze(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const selected = available.find((document) => document.id === data.get('document'))
    const body = mode === 'text' ? {text: data.get('text')} : {
      document: selected?.id, first: Number(data.get('first') || 1), last: data.get('last') ? Number(data.get('last')) : null,
    }
    setBusy(true); setError(''); setResult(undefined)
    try {
      setResult(await json<Result>('/projects/' + projectId + '/style-analysis', token, 'POST', {
        ...body, profile_confirmed: data.has('profile'),
      }))
      setSource(selected)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'A análise não pôde ser concluída.')
    } finally {
      setBusy(false)
    }
  }

  return <>
    <div className="page-heading"><div><h1>Análise de estilo</h1><p>Confira padrões de escrita em texto colado ou em páginas da biblioteca.</p></div></div>
    <section className="panel">
      <h2>Selecionar trecho</h2>
      <form className="stack" onSubmit={analyze}>
        <label>Origem<select value={mode} disabled={busy} onChange={(event) => {
          setMode(event.target.value as 'text' | 'document'); setResult(undefined); setError('')
        }}><option value="text">Texto colado</option><option value="document" disabled={!available.length}>Documento da biblioteca</option></select></label>
        {mode === 'text' ? <label>Trecho para análise<textarea name="text" rows={7} maxLength={60000} required disabled={busy}/></label>
          : <>
            <label>Documento<select name="document" aria-label="Documento" required defaultValue="" disabled={busy}>
              <option value="" disabled>Selecione um documento</option>
              {available.map((document) => <option key={document.id} value={document.id}>{document.name}</option>)}
            </select></label>
            <div className="columns">
              <label>Página inicial<input type="number" name="first" min={1} max={1500} defaultValue={1} disabled={busy}/></label>
              <label>Página final<input type="number" name="last" min={1} max={1500} placeholder="Por padrão, apenas a inicial" disabled={busy}/></label>
            </div>
          </>}
        <label className="toggle"><input type="checkbox" name="profile" disabled={busy}/> Confirmo que o trecho corresponde ao idioma e ao gênero do corpus de calibração.</label>
        <button className="primary" disabled={busy}><ScanText size={17}/> {busy ? 'Analisando…' : 'Analisar estilo'}</button>
      </form>
      {error && <p className="notice error" role="alert">{error}</p>}
    </section>
    {result && <section className="panel stack" aria-label="Resultados da análise">
      <h2>Resultados por trecho</h2>
      <p className="notice">Use os sinais para orientar a revisão humana. Estilo e frequência em uma amostra não comprovam autoria.</p>
      {result.calibration ? <p>Corpus de calibração {result.calibration.corpus} · {result.calibration.samples} trechos na validação · {number.format(result.calibration.coverage * 100)}% de cobertura</p>
        : <p>O servidor ainda precisa de um corpus validado para exibir estimativas percentuais.</p>}
      {result.results.map((item, index) => <article className="finding" key={index}>
        <div className="finding-head"><strong>{item.page === null ? 'Trecho ' + (index + 1) : 'Página ' + item.page}</strong>
          {item.words > 0 && <small>{item.words} palavras · {item.sentences} frases</small>}
        </div>
        {item.score === null
          ? <p>{item.reason === 'extracao_em_revisao' ? 'A extração desta página está marcada para revisão.'
              : 'Amostra insuficiente. Use pelo menos ' + result.minimum_words + ' palavras e ' + result.minimum_sentences + ' frases.'}</p>
          : <>
            <p><strong>Índice estilístico {number.format(item.score)} de 100</strong></p>
            {item.estimate ? <p><strong>Estimativa para o rótulo IA no corpus {number.format(item.estimate.percent)}%</strong> · Intervalo amostral de {number.format(item.estimate.interval[0])}% a {number.format(item.estimate.interval[1])}% em {item.estimate.samples} trechos na mesma faixa de índice.</p>
              : item.reason === 'perfil_nao_confirmado' ? <p>Confirme a correspondência com o corpus para habilitar a estimativa.</p>
              : item.reason === 'faixa_sem_amostra' ? <p>O corpus ainda tem poucas amostras nesta faixa.</p> : null}
            <ul>{item.signals.map((signal) => <li key={signal.id}>{signal.label} · {signal.id === 'regularidade'
              ? number.format(signal.value) + ' de coeficiente de variação'
              : number.format(signal.value * 100) + '%'}</li>)}</ul>
          </>}
        {item.excerpt && <details><summary>Ver trecho analisado</summary><blockquote>{item.excerpt}</blockquote></details>}
        {source?.format === 'pdf' && item.page !== null &&
          <button className="text-button" onClick={() => open({document: source.id, name: source.name,
            page: item.page!, quote: item.excerpt.length <= 240 ? item.excerpt : undefined})}>Abrir página no PDF <ArrowUpRight size={15}/></button>}
      </article>)}
    </section>}
  </>
}

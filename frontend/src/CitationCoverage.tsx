import {useState, type FormEvent} from 'react'
import {json, type BibliographyAvailability, type CitationCheck} from './client'

export const citationReasons: Record<string, string> = {
  sem_bibliografia: 'Bibliografia indisponível', autor_institucional: 'Autor institucional sem correspondência',
  ano_divergente: 'Ano divergente', grafia_divergente: 'Possível grafia divergente',
  metadados_incompletos: 'Metadados incompletos', ausente: 'Fonte não localizada na biblioteca',
  referencia_ambigua: 'Mais de uma fonte possível',
}
export function LibraryCoverage({coverage, pending}: {
  coverage: BibliographyAvailability['library_coverage']; pending: BibliographyAvailability['library_pending']
}) {
  return <>
    <p>{coverage.available} entradas com PDF na biblioteca · {coverage.ambiguous} ambíguas · {coverage.unavailable} sem PDF identificado</p>
    {pending.length > 0 && <details>
      <summary>Entradas sem PDF identificado ou com mais de um PDF possível</summary>
      <ul>{pending.map((item, index) => <li key={index}>{item.entry} · {item.status === 'ambiguous' ? 'Ambígua' : 'PDF ausente'}</li>)}</ul>
    </details>}
  </>
}

export function CitationCoverage({path, token, initial}: {path: string; token: string; initial?: CitationCheck}) {
  const [coverage, setCoverage] = useState(initial)
  const [bibliography, setBibliography] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [doiCheck, setDoiCheck] = useState<{doi: string; status: string; registered_title: string}>()

  async function update(citation?: string, article?: string) {
    setBusy(true); setError('')
    try {
      setCoverage(citation ? await json(path, token, 'PUT', {citation, article}) : await json(path, token))
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao conferir referências.') }
    finally { setBusy(false) }
  }

  function choose(event: FormEvent<HTMLFormElement>, citation: string) {
    event.preventDefault()
    const article = String(new FormData(event.currentTarget).get('article') ?? '')
    if (article) void update(citation, article)
  }

  async function verifyDoi(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const doi = String(new FormData(event.currentTarget).get('doi') ?? '')
    if (!doi || busy) return
    setBusy(true); setError(''); setDoiCheck(undefined)
    try { setDoiCheck(await json(path + '/doi?doi=' + encodeURIComponent(doi), token)) }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao consultar o Crossref.') }
    finally { setBusy(false) }
  }

  async function saveBibliography(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true); setError('')
    try {
      setCoverage(await json(path.replace(/\/citations$/, '/bibliography'), token, 'PUT', {bibliography}))
      setBibliography('')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao salvar a bibliografia.') }
    finally { setBusy(false) }
  }

  return <div className="stack" aria-label="Cobertura de referências">
    {coverage ? <>
      <p aria-live="polite">{coverage.counts.located} citações localizadas · {coverage.counts.ambiguous} ambíguas · {coverage.counts.missing} ausentes</p>
      {coverage.coverage_percent != null && coverage.coverage_percent < 30 && <p className="notice">
        Cobertura de {coverage.coverage_percent.toLocaleString('pt-BR')}%. {coverage.counts.ambiguous + coverage.counts.missing} referências ainda precisam de conferência.
        Você pode fornecer a bibliografia, importar as fontes na Biblioteca ou prosseguir com a cobertura atual.</p>}
      <details><summary>Fornecer lista de referências</summary>
        <form className="stack" onSubmit={saveBibliography}>
          <label>Bibliografia<textarea value={bibliography} onChange={(event) => setBibliography(event.target.value)} maxLength={280000} required/></label>
          <label>Anexar bibliografia em texto<input type="file" accept=".txt,.md,text/plain,text/markdown" disabled={busy} onChange={async (event) => {
            const file = event.target.files?.[0]
            if (!file) return
            try {
              if (file.size > 1120000) throw new Error('A lista de referências excede o tamanho permitido.')
              setBibliography((await file.text()).slice(0, 280000)); setError('')
            } catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao ler o arquivo.') }
          }}/></label>
          <button className="secondary" disabled={busy || !bibliography.trim()}>Salvar bibliografia e conferir</button>
        </form>
      </details>
      {coverage.truncated && <p>A conferência prévia considerou os primeiros 200 marcadores identificados.</p>}
      {coverage.pending.length > 0 && <details open><summary>Referências para conferir</summary>
        <ul className="stack">{coverage.pending.map((row) => <li key={row.citation}>
          <p><strong>{row.citation}</strong> · p. {row.pages.join(', ')}</p>
          {row.reason && <p>{citationReasons[row.reason] ?? row.reason}</p>}
          {!row.candidates.length ? <p>Importe o artigo correspondente na Biblioteca.</p> : <form className="button-row" onSubmit={(event) => choose(event, row.citation)}>
            <select name="article" required disabled={busy} aria-label={'Artigo para ' + row.citation} defaultValue="">
              <option value="">Escolha a referência correta</option>
              {row.candidates.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
            <button className="secondary" disabled={busy}>Usar esta fonte</button>
          </form>}
        </li>)}</ul>
      </details>}
      {coverage.bibliography && <details>
        <summary>Conferência da bibliografia</summary>
        <div className="stack">
          <p>{coverage.bibliography.entries} entradas · {coverage.bibliography.missing_count} citações sem entrada · {coverage.bibliography.unused_count} entradas sem citação localizada</p>
          {coverage.bibliography.library_coverage && <LibraryCoverage coverage={coverage.bibliography.library_coverage}
            pending={coverage.bibliography.library_pending ?? []}/>}
          {!!coverage.bibliography.missing.length && <ul>{coverage.bibliography.missing.map((item) => <li key={item.citation}>
            {item.citation} · p. {item.pages.join(', ')}
          </li>)}</ul>}
          {coverage.bibliography.mismatches.map((item) => <p key={item.citation}>{item.citation} · {item.reason}. Confira {item.suggestion}.</p>)}
          {!!coverage.bibliography.unused.length && <details><summary>Entradas sem citação localizada</summary>
            <ul>{coverage.bibliography.unused.map((entry, index) => <li key={index}>{entry}</li>)}</ul>
          </details>}
          {!!coverage.bibliography.dois.length && <form className="button-row" onSubmit={(event) => void verifyDoi(event)}>
            <label>DOI da bibliografia<select name="doi" defaultValue="" required>
              <option value="">Selecione</option>{coverage.bibliography.dois.map((doi) => <option key={doi}>{doi}</option>)}
            </select></label>
            <button className="secondary" disabled={busy}>Conferir no Crossref</button>
          </form>}
          {doiCheck && <p role="status">{doiCheck.doi} · {doiCheck.status === 'match' ? 'Título confirmado' :
            doiCheck.status === 'different' ? 'Confira o título registrado' : 'Registro sem título verificável'}
            {doiCheck.registered_title && ` · ${doiCheck.registered_title}`}</p>}
        </div>
      </details>}
    </> : <button type="button" className="secondary" disabled={busy} onClick={() => void update()}>{busy ? 'Conferindo…' : 'Conferir referências do material'}</button>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </div>
}

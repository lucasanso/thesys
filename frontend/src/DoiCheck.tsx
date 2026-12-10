import { useState } from 'react'
import { json } from './client'

type Check = {
  doi: string; status: 'found' | 'not_found'
  comparison?: {field: string; local: string | number | null; registered: string | number | null;
    state: 'match' | 'different' | 'missing' | 'unavailable'}[]
}
const fields: Record<string, string> = {title: 'Título', authors: 'Autores', year: 'Ano'}
const states = {match: 'Coincide', different: 'Difere', missing: 'Falta na biblioteca', unavailable: 'Sem dado no registro'}

export function DoiCheck({documentId, doi, token}: {documentId: string; doi: string; token: string}) {
  const [result, setResult] = useState<Check>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function lookup() {
    setBusy(true); setError(''); setResult(undefined)
    try {
      setResult(await json<Check>('/documents/' + documentId + '/verify-doi', token, 'POST'))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'A consulta não pôde ser concluída.')
    } finally { setBusy(false) }
  }
  return <details className="doi-check">
    <summary>Consultar DOI no Crossref</summary>
    <div className="stack">
      <small>A consulta envia apenas o DOI {doi} ao Crossref.</small>
      <button className="secondary" onClick={lookup} disabled={busy}>{busy ? 'Consultando…' : 'Consultar registro'}</button>
      {error && <p className="notice error" role="alert">{error}</p>}
      {result?.status === 'not_found' && <p className="notice" role="status">O Crossref não encontrou este DOI. Confirme a referência com o editor do artigo.</p>}
      {result?.status === 'found' && <div className="doi-results" role="status">
        {result.comparison?.map((item) => <div key={item.field} className="doi-field">
          <strong>{fields[item.field]} · {states[item.state]}</strong>
          {item.state !== 'match' && <span>Biblioteca · {item.local || '—'}</span>}
          <span>{item.state === 'match' ? '' : 'Crossref · '}{item.registered || '—'}</span>
        </div>)}
      </div>}
    </div>
  </details>
}

import {useRef, useState, type FormEvent} from 'react'
import {ArrowRight, Plus, ScanText, Upload} from 'lucide-react'
import {json, request, uploadFiles, type Document, type Project, type UploadResult} from './client'

export function ResearchModes({analysis, select}: {analysis: boolean; select: (analysis: boolean) => void}) {
  return <div className="research-modes" role="group" aria-label="Modo do Thesys">
    <button type="button" aria-pressed={!analysis} onClick={() => select(false)}>Perguntar</button>
    <button type="button" aria-pressed={analysis} onClick={() => select(true)}>Análise</button>
  </div>
}

function ImportMaterial({project, path, token, target, disabled, added}: {
  project: string; path: string; token: string; target: boolean; disabled: boolean; added: (ids: string[]) => void
}) {
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')
  const destination = target ? 'material' : 'fontes'

  async function submit(event: FormEvent<HTMLFormElement>, type: 'documents' | 'text') {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    setBusy(true); setError(''); setFeedback('')
    try {
      const files = type === 'text'
        ? [await json<UploadResult>(path + '/text', token, 'POST', Object.fromEntries(fields))]
        : await uploadFiles(project, path + '/documents', token, fields,
          (sent, total) => setFeedback(`${sent}/${total} arquivos enviados.`))
      const ids = files.flatMap((file) => file.id && !file.error ? [file.id] : [])
      const errors = files.flatMap((file) => file.error ? [`${file.name} · ${file.error}`] : [])
      if (errors.length) setError(errors.join('\n'))
      if (ids.length) {
        added(ids)
        form.reset()
        setFeedback(ids.length === 1 ? 'Documento selecionado para a análise.' : `${ids.length} documentos selecionados para a análise.`)
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao importar o material.') }
    finally { setBusy(false) }
  }

  return <details>
    <summary>{target ? 'Enviar arquivo ou colar material' : 'Enviar arquivos ou colar uma fonte'}</summary>
    <form className="stack" onSubmit={(event) => void submit(event, 'documents')}>
      <label>{target ? 'Arquivo do material' : 'Arquivos das fontes'}
        <input type="file" name="files" accept=".pdf,.docx" required multiple={!target} disabled={disabled || busy}/>
      </label>
      <button className="secondary" disabled={disabled || busy}><Upload size={16}/> {target ? 'Importar material' : 'Importar fontes'}</button>
    </form>
    <form className="stack" onSubmit={(event) => void submit(event, 'text')}>
      <label>Título do texto {target ? 'do material' : 'da fonte'}<input name="name" maxLength={180} required disabled={disabled || busy}/></label>
      <label>Texto {target ? 'do material' : 'da fonte'}<textarea name="text" rows={4} maxLength={300000} required disabled={disabled || busy}/></label>
      <button className="secondary" disabled={disabled || busy}><Plus size={16}/> Adicionar texto {target ? 'do material' : 'da fonte'}</button>
    </form>
    {feedback && <p role="status">{feedback}</p>}
    {error && <p className="notice error upload-message" role="alert" aria-label={`Importação de ${destination}`}>{error}</p>}
  </details>
}

export function ComparisonMode({project, documents, token, refresh, open, settings, fail}: {
  project: Project; documents: Document[]; token: string; refresh: () => Promise<void>; open: (id: string) => void;
  settings: () => void; fail: (reason: unknown) => void
}) {
  const [document, setDocument] = useState('')
  const [sources, setSources] = useState<string[]>([])
  const [sourceOption, setSourceOption] = useState('')
  const [busy, setBusy] = useState(false)
  const submission = useRef<{body: string; key: string}>(undefined)
  const path = '/projects/' + project.id + '/analysis'
  const selected = [document, ...sources].filter(Boolean).map((id) => ({id, doc: documents.find((doc) => doc.id === id)}))
  const ready = document && sources.length > 0 && selected.every(({doc}) => doc?.status === 'ready')

  function chooseTarget(id: string) {
    setDocument(id)
    setSources((current) => current.filter((source) => source !== id))
  }
  function addSources(ids: string[]) {
    setSources((current) => [...new Set([...current, ...ids])].filter((source) => source !== document))
  }
  async function start() {
    if (!ready || busy || !project.consent) return
    const body = JSON.stringify({document, sources})
    const attempt = submission.current?.body === body ? submission.current : {body, key: crypto.randomUUID()}
    submission.current = attempt
    setBusy(true)
    try {
      const response = await request(path, token, {method: 'POST', body, headers: {'Idempotency-Key': attempt.key}})
      const run = await response.json() as {id: string}
      submission.current = undefined
      open(run.id)
      await refresh()
    } catch (reason) { fail(reason) }
    finally { setBusy(false) }
  }

  return <>
    <div className="page-heading"><div><h1>Análise</h1><p>Compare o texto integral do material com as fontes selecionadas.</p></div></div>
    <div className="columns">
      <section className="panel stack">
        <h2>Material a analisar</h2>
        <label>Material da biblioteca<select value={document} onChange={(event) => chooseTarget(event.target.value)} disabled={busy}>
          <option value="">Selecione o material</option>
          {documents.map((doc) => <option key={doc.id} value={doc.id}>{doc.name}</option>)}
        </select></label>
        <ImportMaterial project={project.id} path={path} token={token} target disabled={busy} added={([id]) => {
          chooseTarget(id); void refresh().catch(fail)
        }}/>
      </section>
      <section className="panel stack">
        <h2>Fontes de comparação</h2>
        <label>Fonte da biblioteca<select value={sourceOption} onChange={(event) => setSourceOption(event.target.value)} disabled={busy}>
          <option value="">Selecione uma fonte</option>
          {documents.filter((doc) => doc.id !== document && !sources.includes(doc.id)).map((doc) =>
            <option key={doc.id} value={doc.id}>{doc.name}</option>)}
        </select></label>
        <button className="secondary" type="button" disabled={!sourceOption || sourceOption === document || busy} onClick={() => {
          addSources([sourceOption]); setSourceOption('')
        }}><Plus size={16}/> Adicionar fonte</button>
        {sources.length > 0 && <ul className="chat-source-list" aria-label="Fontes selecionadas">{sources.map((id) => <li key={id}>
          <span>{selected.find((item) => item.id === id)?.doc?.name ?? 'Carregando fonte…'}</span>
          <button className="text-button" type="button" disabled={busy} onClick={() => setSources((current) => current.filter((item) => item !== id))}>Remover</button>
        </li>)}</ul>}
        <ImportMaterial project={project.id} path={path} token={token} target={false} disabled={busy} added={(ids) => {
          addSources(ids); void refresh().catch(fail)
        }}/>
      </section>
    </div>
    {selected.some(({doc}) => !doc || ['queued', 'running'].includes(doc.status)) && <p className="notice" role="status">Aguardando extração do texto.</p>}
    {selected.filter(({doc}) => doc?.error).map(({id, doc}) => <p key={id} className="notice error" role="alert">{doc?.name} · {doc?.error}</p>)}
    {!project.consent && <p className="notice">Autorize o envio de texto ao modelo.
      <button className="text-button" type="button" onClick={settings}>Revisar consentimento <ArrowRight size={15}/></button>
    </p>}
    <div className="button-row"><button className="primary" type="button" disabled={!ready || busy || !project.consent} onClick={() => void start()}>
      <ScanText size={16}/> {busy ? 'Iniciando…' : 'Iniciar análise'}
    </button></div>
  </>
}

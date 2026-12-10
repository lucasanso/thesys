import {useEffect, useRef, useState, type FormEvent} from 'react'
import {ArrowRight, FileText, ScanText, Upload} from 'lucide-react'
import {json, request, uploadFiles, waitForDocument, type Document, type Project, type Source, type UploadResult} from './client'
import {ThesisSections} from './ThesisSections'

export function DeepAnalysis(props: {
  project: Project; articles: number; token: string; refresh: () => Promise<void>; open: (id: string) => void;
  settings: () => void; documents: Document[]; preview: (source: Source) => void; visible: boolean
}) {
  const [sections, setSections] = useState(false)
  const [reports, setReports] = useState<Partial<Record<'whole' | 'sections', string>>>({})
  const pane = sections ? 'sections' : 'whole'
  const currentView = useRef({pane, visible: props.visible})
  currentView.current = {pane, visible: props.visible}

  function analysisStarted(id: string, origin: 'whole' | 'sections') {
    setReports((previous) => ({...previous, [origin]: id}))
    if (currentView.current.visible && currentView.current.pane === origin) props.open(id)
  }

  return <>
    <div className="page-heading"><div><h1>Análise profunda</h1><p>Envie o material. O Thesys verifica as afirmações e busca evidências nos artigos da biblioteca.</p></div></div>
    <div className="mode-select" role="group" aria-label="Escopo da análise">
      <button className="secondary" type="button" aria-pressed={!sections} onClick={() => setSections(false)}>Material inteiro</button>
      <button className="secondary" type="button" aria-pressed={sections} onClick={() => setSections(true)}>Seções da tese</button>
    </div>
    {reports[pane] && <div className="notice" role="status">
      Análise iniciada. <button className="text-button" type="button" onClick={() => {
        const id = reports[pane]
        if (id) props.open(id)
      }}>Abrir relatório <ArrowRight size={15}/></button>
    </div>}
    <div className="retained-pane" hidden={sections}><WholeMaterial {...props} open={(id) => analysisStarted(id, 'whole')}/></div>
    <div className="retained-pane" hidden={!sections}><ThesisSections {...props} open={(id) => analysisStarted(id, 'sections')}/></div>
  </>
}

function WholeMaterial({project, articles, token, refresh, open, settings}: {
  project: Project; articles: number; token: string; refresh: () => Promise<void>; open: (id: string) => void;
  settings: () => void
}) {
  const [mode, setMode] = useState<'file' | 'text'>('file')
  const [progress, setProgress] = useState('')
  const [error, setError] = useState('')
  const submission = useRef<{body: string; key: string}>(undefined)
  const active = useRef<AbortController>(null)
  const path = '/projects/' + project.id + '/analysis'
  const needsConsent = articles > 0 && !project.consent
  useEffect(() => () => active.current?.abort(), [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (progress || needsConsent) return
    const fields = new FormData(event.currentTarget)
    const controller = new AbortController()
    active.current = controller
    setError('')
    setProgress('Recebendo material…')
    try {
      let uploaded: UploadResult
      if (mode === 'text') {
        uploaded = await json(path + '/text', token, 'POST', {
          name: String(fields.get('name') ?? '').trim() || 'Texto para análise', text: fields.get('text'),
        })
      } else {
        const file = fields.get('file')
        if (!(file instanceof File) || !file.size) throw new Error('Selecione um PDF ou DOCX.')
        const body = new FormData()
        body.append('files', file)
        const received = await uploadFiles(project.id, path + '/documents', token, body)
        uploaded = received[0]
      }
      if (!uploaded?.id || uploaded.error) throw new Error(uploaded?.error || 'Não foi possível importar o material.')
      controller.signal.throwIfAborted()
      setProgress('Extraindo o texto…')
      await waitForDocument(project.id, token, uploaded.id, controller.signal)
      setProgress('Iniciando análise…')
      const body = JSON.stringify({document: uploaded.id, material_kind: fields.get('material_kind'),
        language: fields.get('language') || null, profile_confirmed: fields.has('profile')})
      const attempt = submission.current?.body === body ? submission.current : {body, key: crypto.randomUUID()}
      submission.current = attempt
      const response = await request(path, token, {method: 'POST', body, signal: controller.signal, headers: {'Idempotency-Key': attempt.key}})
      const run = await response.json() as {id: string}
      submission.current = undefined
      if (!controller.signal.aborted) {
        open(run.id)
        await refresh()
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Falha ao iniciar a análise.')
    }
    finally { active.current = null; setProgress('') }
  }

  return <section className="panel">
      <h2>Material a analisar</h2>
      <div className="mode-select" role="group" aria-label="Formato do material">
        <button className="secondary" type="button" aria-pressed={mode === 'file'} disabled={Boolean(progress)} onClick={() => setMode('file')}><Upload size={16}/> PDF ou DOCX</button>
        <button className="secondary" type="button" aria-pressed={mode === 'text'} disabled={Boolean(progress)} onClick={() => setMode('text')}><FileText size={16}/> Colar texto</button>
      </div>
      <form className="stack" onSubmit={(event) => void submit(event)}>
        <div className="retained-pane" hidden={mode !== 'file'}>
          <label>Arquivo do material<input type="file" name="file" accept=".pdf,.docx" required disabled={mode !== 'file' || Boolean(progress)}/></label>
        </div>
        <div className="retained-pane" hidden={mode !== 'text'}>
          <label>Título do texto<input name="name" maxLength={180} disabled={mode !== 'text' || Boolean(progress)}/></label>
          <label>Texto do material<textarea name="text" rows={8} maxLength={300000} required disabled={mode !== 'text' || Boolean(progress)}/></label>
        </div>
        <div className="columns">
          <label>Tipo do material<select name="material_kind" disabled={Boolean(progress)}>
            <option value="other">Outro texto</option><option value="thesis">Tese</option><option value="article">Artigo</option>
          </select></label>
          <label>Idioma do material<select name="language" disabled={Boolean(progress)}>
            <option value="">Identificar automaticamente</option><option value="pt">Português</option><option value="en">Inglês</option>
          </select></label>
        </div>
        <details><summary>Opções da estimativa de estilo</summary>
          <label className="toggle"><input type="checkbox" name="profile" disabled={Boolean(progress)}/> Confirmo que o material corresponde ao corpus de calibração acadêmico em português.</label>
        </details>
        {articles === 0 && <p className="notice">A biblioteca ainda não tem artigos disponíveis. A verificação factual ficará indeterminada.</p>}
        {needsConsent && <p className="notice">Autorize o envio dos trechos ao modelo para verificá-los.
          <button className="text-button" type="button" onClick={settings}>Revisar consentimento <ArrowRight size={15}/></button>
        </p>}
        <button className="primary" disabled={Boolean(progress) || needsConsent}><ScanText size={16}/> Iniciar análise</button>
        {progress && <p role="status">{progress}</p>}
        {error && <p className="notice error" role="alert">{error}</p>}
      </form>
  </section>
}

import {useEffect, useRef, useState, type FormEvent} from 'react'
import {ArrowRight, Eye, Plus, ScanText, Upload, X} from 'lucide-react'
import {json, request, uploadFiles, waitForDocument, type Document, type Estimate, type PageRange, type Project, type Source, type ThesisSection} from './client'
import {CitationCoverage} from './CitationCoverage'
import {RunEstimate} from './PilotPanel'

const suggestions = ['Elementos pré-textuais', 'Resumo', 'Abstract', 'Sumário', 'Introdução', 'Desenvolvimento',
  'Referencial teórico', 'Metodologia', 'Resultados', 'Discussão', 'Conclusão', 'Referências', 'Apêndices', 'Anexos']
const guide = 'https://doi.org/10.11606/9786598386221'
type Draft = {id: string; title: string; pages: string}
type SectionMap = {pages: number; sections: ThesisSection[]}

function rangesFor(pages: string, maximum: number): PageRange[] {
  return pages.split(',').flatMap((value) => {
    const match = /^\s*(\d{1,4})(?:\s*[-–]\s*(\d{1,4}))?\s*$/.exec(value)
    if (!match) return []
    const first = Number(match[1])
    const last = Number(match[2] ?? first)
    return first > 0 && first <= last && last <= maximum ? [{first, last}] : []
  })
}

export function ThesisSections({project, documents, articles, token, preview, open, refresh, settings}: {
  project: Project; documents: Document[]; articles: number; token: string; preview: (source: Source) => void;
  open: (id: string) => void; refresh: () => Promise<void>; settings: () => void
}) {
  const [documentId, setDocumentId] = useState('')
  const [total, setTotal] = useState(0)
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [selected, setSelected] = useState('')
  const [progress, setProgress] = useState('')
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')
  const [inheritanceLimit, setInheritanceLimit] = useState('3')
  const [profile, setProfile] = useState('padrao')
  const [citationOnly, setCitationOnly] = useState(false)
  const validInheritanceLimit = /^\d{1,2}$/.test(inheritanceLimit) && Number(inheritanceLimit) <= 50
  const [prepared, setPrepared] = useState<{body: string; signature: string; estimate: Estimate; title: string}>()
  const controller = useRef<AbortController>(null)
  const submission = useRef<{signature: string; key: string}>(undefined)
  const path = `/projects/${project.id}/analysis`
  const sectionPath = `${path}/documents/${documentId}/sections`
  const document = documents.find((item) => item.id === documentId)
  const needsConsent = articles > 0 && !project.consent
  useEffect(() => () => controller.current?.abort(), [])
  useEffect(() => {
    let current = true
    if (documentId) {
      void json<SectionMap>(sectionPath, token).then((map) => {
        if (!current) return
        setTotal(map.pages)
        setDrafts(map.sections.map((item) => ({id: item.id, title: item.title,
          pages: item.ranges.map((range) => range.first === range.last ? `${range.first}` : `${range.first}-${range.last}`).join(', ')})))
        setSelected(map.sections[0]?.id ?? '')
      }).catch((reason) => { if (current) setError(reason instanceof Error ? reason.message : 'Não foi possível abrir as seções.') })
    }
    return () => { current = false }
  }, [documentId, sectionPath, token])

  function chooseDocument(id: string) {
    if (id === documentId) return
    setDocumentId(id); setTotal(0); setDrafts([]); setSelected(''); setError(''); setFeedback(''); setPrepared(undefined)
  }
  function chooseSection(id: string) {
    if (id === selected) return
    setSelected(id); setPrepared(undefined)
  }
  function showPage(page: number) {
    if (document) preview({document: document.id, name: document.name, page, format: 'pdf'})
  }
  function addSection() {
    const id = crypto.randomUUID()
    const title = ['Introdução', 'Desenvolvimento', 'Conclusão', 'Referências'].find((item) =>
      !drafts.some((draft) => draft.title === item)) ?? ''
    setDrafts((current) => [...current, {id, title, pages: ''}]); chooseSection(id); setFeedback('')
  }
  function removeSection(id: string) {
    const remaining = drafts.filter((item) => item.id !== id)
    setDrafts(remaining)
    if (selected === id) setSelected(remaining[0]?.id ?? '')
    setPrepared(undefined); setFeedback('')
  }
  function updateSection(id: string, key: 'title' | 'pages', value: string) {
    setDrafts((current) => current.map((draft) => draft.id === id ? {...draft, [key]: value} : draft))
    setFeedback(''); setError(''); setPrepared(undefined)
  }
  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const reader = new AbortController()
    controller.current = reader
    setProgress('Recebendo PDF…'); setError('')
    try {
      const [uploaded] = await uploadFiles(project.id, path + '/documents', token, fields)
      if (!uploaded?.id || uploaded.error) throw new Error(uploaded?.error || 'Não foi possível importar o PDF.')
      reader.signal.throwIfAborted()
      setProgress('Extraindo as páginas…')
      await waitForDocument(project.id, token, uploaded.id, reader.signal)
      reader.signal.throwIfAborted()
      await refresh()
      if (!reader.signal.aborted) chooseDocument(uploaded.id)
    } catch (reason) {
      if (!reader.signal.aborted) setError(reason instanceof Error ? reason.message : 'Falha ao importar o PDF.')
    }
    finally { controller.current = null; setProgress('') }
  }
  async function save(run?: string) {
    if (!documentId || progress || (run && needsConsent)) return
    const pending = new AbortController()
    controller.current = pending
    setProgress(run ? 'Estimando análise da seção…' : 'Salvando seções…'); setError(''); setFeedback('')
    try {
      const saved = await request(sectionPath, token, {method: 'PUT', body: JSON.stringify({sections: drafts}), signal: pending.signal})
      const payload = await saved.json() as SectionMap
      if (!run) {
        setFeedback('Seções salvas.')
        return
      }
      const section = payload.sections.find((item) => item.id === run)
      if (!section) throw new Error('Selecione uma seção salva.')
      const body = JSON.stringify({document: documentId, section_id: run, material_kind: 'thesis',
        citation_inheritance_paragraphs: Number(inheritanceLimit), citation_only: citationOnly, profile})
      const signature = JSON.stringify([body, section])
      const estimate = await json<Estimate>(path + '/preview', token, 'POST', JSON.parse(body))
      if (!pending.signal.aborted) setPrepared({body, signature, estimate, title: section.title})
    } catch (reason) { if (!pending.signal.aborted) setError(reason instanceof Error ? reason.message : 'Não foi possível preparar a análise.') }
    finally { controller.current = null; setProgress('') }
  }

  async function queue() {
    if (!prepared || progress || needsConsent) return
    const {body, signature} = prepared
    const pending = new AbortController()
    controller.current = pending
    setProgress('Iniciando análise da seção…'); setError(''); setFeedback('')
    try {
      const attempt = submission.current?.signature === signature ? submission.current : {signature, key: crypto.randomUUID()}
      submission.current = attempt
      const response = await request(path, token, {method: 'POST', body, signal: pending.signal, headers: {'Idempotency-Key': attempt.key}})
      const created = await response.json() as {id: string}
      submission.current = undefined
      if (!pending.signal.aborted) {
        setPrepared(undefined)
        open(created.id)
        await refresh()
      }
    } catch (reason) { if (!pending.signal.aborted) setError(reason instanceof Error ? reason.message : 'Não foi possível concluir a operação.') }
    finally { controller.current = null; setProgress('') }
  }

  const allocated = new Set<number>()
  const bands = drafts.flatMap((draft) => rangesFor(draft.pages, total).map((range) => {
    for (let page = range.first; page <= range.last; page++) allocated.add(page)
    return {id: draft.id, title: draft.title, ...range}
  }))
  return <section className="panel section-flow" aria-label="Editor de seções da tese">
    <h2>Seções da tese</h2>
    <label>PDF da tese<select value={documentId} disabled={Boolean(progress)} onChange={(event) => chooseDocument(event.target.value)}>
      <option value="">Selecione um PDF da biblioteca</option>
      {documents.filter((item) => item.format === 'pdf' && item.status === 'ready').map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>
    <details className="details-card"><summary>Enviar PDF da tese</summary>
      <form className="stack" onSubmit={(event) => void upload(event)}>
        <label>Arquivo PDF<input type="file" name="files" accept=".pdf,application/pdf" required disabled={Boolean(progress)}/></label>
        <button className="secondary" disabled={Boolean(progress)}><Upload size={16}/> Importar PDF</button>
      </form>
    </details>
    {total > 0 && <>
      <div className="thesis-map">
        <div className="page-heading"><div><h3>Mapa de páginas</h3><p>{allocated.size} de {total} páginas em seções</p></div>
          <button className="text-button" onClick={() => showPage(1)}><Eye size={16}/> Abrir PDF</button>
        </div>
        <div className="thesis-map-track" aria-label="Mapa de páginas do PDF">{bands.map((band, index) =>
          <button key={`${band.id}-${index}`} type="button" aria-pressed={selected === band.id} disabled={Boolean(progress)}
            aria-label={`${band.title || 'Seção'} · páginas ${band.first} a ${band.last}`}
            title={`${band.title || 'Seção'} · páginas ${band.first} a ${band.last}`}
            style={{left: `${100 * (band.first - 1) / total}%`, width: `${100 * (band.last - band.first + 1) / total}%`}}
            onClick={() => chooseSection(band.id)}/>)}</div>
        <div className="thesis-map-scale"><small>Página 1</small><small>Página {total}</small></div>
      </div>
      <p>Use intervalos como 1–12 ou 15–18, 21–23. Os nomes sugeridos seguem a estrutura geral da USP e podem ser editados. <a className="text-button" href={guide} target="_blank" rel="noreferrer">Diretrizes da USP <ArrowRight size={13}/></a></p>
      <datalist id="thesis-section-titles">{suggestions.map((name) => <option key={name} value={name}/>)}</datalist>
      <div className="thesis-section-list">{drafts.map((draft, index) => {
        const first = rangesFor(draft.pages, total)[0]?.first
        return <article className="thesis-card" key={draft.id} data-selected={selected === draft.id}>
          <label>Nome da seção<input value={draft.title} list="thesis-section-titles" maxLength={120} disabled={Boolean(progress)} onChange={(event) => updateSection(draft.id, 'title', event.target.value)}/></label>
          <label>Páginas<input value={draft.pages} placeholder="1–12" maxLength={800} disabled={Boolean(progress)} onChange={(event) => updateSection(draft.id, 'pages', event.target.value)}/></label>
          <div className="button-row">
            <label className="toggle"><input type="radio" name="selected-thesis-section" checked={selected === draft.id} disabled={Boolean(progress)}
              onChange={() => chooseSection(draft.id)}/> Selecionar</label>
            <button className="text-button" disabled={!first} onClick={() => showPage(first ?? 1)}>Ver página</button>
            <button className="icon" type="button" aria-label={`Remover seção ${index + 1}`} disabled={Boolean(progress)} onClick={() => removeSection(draft.id)}><X size={16}/></button>
          </div>
        </article>
      })}</div>
      {needsConsent && <p className="notice">Autorize o envio de trechos ao modelo. <button className="text-button" onClick={settings}>Revisar consentimento</button></p>}
      {articles > 0 && <details><summary>Opções de verificação</summary>
        <label>Modo de verificação<select value={profile} onChange={(event) => { setProfile(event.target.value); setPrepared(undefined) }} disabled={Boolean(progress)}>
          <option value="rapido">Rápido</option><option value="padrao">Padrão</option><option value="rigoroso">Rigoroso</option>
        </select></label>
        <label className="toggle"><input type="checkbox" checked={citationOnly} disabled={Boolean(progress)} onChange={(event) => {
          setCitationOnly(event.target.checked); setPrepared(undefined)
        }}/> Verificar somente afirmações com citação explícita ou herdada</label>
        <label>Parágrafos subsequentes que podem herdar a citação inicial da subseção
          <input type="number" min={0} max={50} value={inheritanceLimit} disabled={Boolean(progress)} onChange={(event) => {
            setInheritanceLimit(event.target.value); setPrepared(undefined)
          }}/>
        </label>
        {!validInheritanceLimit && <p>Informe um número inteiro entre 0 e 50.</p>}
      </details>}
      <div className="button-row">
        <button className="secondary" disabled={Boolean(progress)} onClick={addSection}><Plus size={16}/> Adicionar seção</button>
        <button className="secondary" disabled={Boolean(progress)} onClick={() => void save()}>Salvar seções</button>
        <button className="primary" disabled={Boolean(progress) || needsConsent || !validInheritanceLimit || !drafts.some((item) => item.id === selected && item.title.trim() && rangesFor(item.pages, total).length)}
          onClick={() => void save(selected)}><ScanText size={16}/> Preparar análise da seção</button>
      </div>
      {prepared && <div className="stack">
        <h3>{prepared.title}</h3>
        <CitationCoverage key={documentId + prepared.body} initial={prepared.estimate.citation_check} token={token} path={`/projects/${project.id}/documents/${documentId}/citations`}/>
        <RunEstimate estimate={prepared.estimate}/>
        <button className="primary" disabled={Boolean(progress) || needsConsent} onClick={() => void queue()}>Iniciar análise da seção</button>
      </div>}
    </>}
    {progress && <p role="status">{progress}</p>}
    {feedback && <p role="status">{feedback}</p>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </section>
}

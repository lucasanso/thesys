import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Activity, ArrowDownToLine, ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, ChevronDown, FileText,
  FolderOpen, GitCompareArrows, LibraryBig, LockKeyhole, LogOut, MessageSquare, Paperclip, Plus, ScanText, Send, Settings2, Upload, Wrench, X,
} from 'lucide-react'
import {
  ask, chatSessionHeader, classes, json, request, uploadFiles, type ArchiveDetails, type ArchivedConversation, type AuditPreview,
  type Confidence, type Conversation, type Document, type Finding, type LiteralOverlap, type Project, type Report,
  type Run, type Source, type Verdict,
} from './client'
import './style.css'
import { StyleAnalysis } from './StyleAnalysis'
import { RevisionComparison } from './RevisionComparison'
import { DoiCheck } from './DoiCheck'
import { ChatSourceList, ChatSources, chatTextLimit } from './ChatSources'
import { Tutorial } from './Tutorial'
import { AnalysisLegend, VerdictBadge, plagiarismRisk, quotedOverlap } from './AnalysisLegend'
import { ComparisonMode, ResearchModes } from './ComparisonMode'

const PdfViewer = lazy(() => import('./PdfViewer'))
const stateLabels: Record<string, string> = {
  queued: 'Na fila', running: 'Em andamento', ready: 'Disponível', completed: 'Concluída',
  cancelled: 'Cancelada', paused: 'Pausada', failed: 'Falhou',
}
const primaryTabs = [
  {key: 'overview', label: 'Visão geral', icon: FolderOpen},
  {key: 'library', label: 'Biblioteca', icon: LibraryBig},
  {key: 'audit', label: 'Auditorias', icon: ScanText},
  {key: 'chat', label: 'Chat', icon: MessageSquare},
  {key: 'tutorial', label: 'Tutorial', icon: BookOpen},
] as const
const toolTabs = [
  {key: 'revisions', label: 'Comparar versões', icon: GitCompareArrows},
  {key: 'style', label: 'Análise de estilo', icon: Activity},
] as const
type Tab = typeof primaryTabs[number]['key'] | typeof toolTabs[number]['key'] | 'settings' | 'analysis'
type ThesisLocation = Pick<Finding, 'quote' | 'location'>

function Mark() { return <div className="mark"><BookOpen size={22} strokeWidth={1.8}/></div> }
function percent(value: number | null | undefined) {
  return value == null ? '—' : value.toLocaleString('pt-BR', {maximumFractionDigits: 1}) + '%'
}
function status(value: string) {
  return <span className={'status status-' + value}><i/>{stateLabels[value] ?? value}</span>
}
function SourceLink({source, open}: {source: Source; open: (source: Source) => void}) {
  return <button className="source" onClick={() => open(source)}><FileText size={15}/>
    <span>{source.name} · {source.format && source.format !== 'pdf' ? 'trecho' : 'p.'} {source.page}</span><ArrowUpRight size={14}/></button>
}
function ConfidenceNote({confidence}: {confidence: Confidence}) {
  return <div className="analysis-confidence">
    <strong>Confiança estimada</strong>
    <span>{confidence.score === null ? 'Não estimável' : `${confidence.score}/100 · ${confidence.level} · índice heurístico`}</span>
    <ul>{confidence.factors.map((factor) => <li key={factor}>{factor}</li>)}</ul>
  </div>
}

function LiteralRisk({overlap, open, showThesis}: {
  overlap: LiteralOverlap; open: (source: Source) => void; showThesis?: (finding: ThesisLocation) => void
}) {
  const location = overlap.location
  const label = overlap.quoted ? quotedOverlap : plagiarismRisk
  return <div className="literal-risk" data-analysis={label}>
    <strong>{label}</strong>
    <p>{overlap.words} palavras consecutivas coincidem com um artigo da biblioteca. Confira a atribuição no original.</p>
    <blockquote>{overlap.source.quote}</blockquote>
    <SourceLink source={overlap.source} open={open}/>
    {location && showThesis && <button className="text-button" onClick={() => showThesis({location, quote: overlap.excerpt})}>
      Trecho da tese · p. {location.page} <ArrowUpRight size={14}/>
    </button>}
  </div>
}
function Panel({children, title, description, action}: {children: ReactNode; title: string; description?: string; action?: ReactNode}) {
  return <section className="panel"><div className="panel-head"><div><h2>{title}</h2>{description && <p>{description}</p>}</div>{action}</div>{children}</section>
}

function App() {
  const [token, setToken] = useState(sessionStorage.getItem('thesys-token') ?? '')
  const [projects, setProjects] = useState<Project[]>([])
  const [projectId, setProjectId] = useState('')
  const [tab, setTab] = useState<Tab>('overview')
  const [documents, setDocuments] = useState<Document[]>([])
  const [runs, setRuns] = useState<Run[]>([])
  const [runId, setRunId] = useState('')
  const [report, setReport] = useState<Report>()
  const [source, setSource] = useState<Source>()
  const [error, setError] = useState('')
  const [newProject, setNewProject] = useState(false)
  const [loading, setLoading] = useState(Boolean(token))
  const current = useRef({project: '', run: '', documentsRequest: 0, reportRequest: 0})
  const project = projects.find((item) => item.id === projectId)
  const [documentSource, setDocumentSource] = useState<{name: string; text: string; page: number; chat?: boolean}>()
  const reportNeedsPolling = !report || ['queued', 'running'].includes(report.status)
  const projectHasWork = [...documents, ...runs].some((item) => item.status === 'queued' || item.status === 'running')

  const fail = useCallback((failure: unknown) => {
    setError(failure instanceof Error ? failure.message : 'Não foi possível concluir a operação.')
  }, [])

  const reload = useCallback(async () => {
    if (!projectId || !token || current.current.project !== projectId) return
    const sequence = ++current.current.documentsRequest
    const [docs, audits] = await Promise.all([
      json<Document[]>('/projects/' + projectId + '/documents', token),
      json<Run[]>('/projects/' + projectId + '/audits', token),
    ])
    if (current.current.project === projectId && current.current.documentsRequest === sequence) {
      setDocuments(docs)
      setRuns(audits)
    }
  }, [projectId, token])

  const reloadReport = useCallback(async () => {
    if (!runId || !token || current.current.run !== runId) return
    const sequence = ++current.current.reportRequest
    const next = await json<Report>('/audits/' + runId + '/results', token)
    if (current.current.run === runId && current.current.reportRequest === sequence) setReport(next)
  }, [runId, token])

  useEffect(() => {
    if (!token) return
    let active = true
    json<Project[]>('/projects', token).then((items) => {
      if (!active) return
      setProjects(items)
      const selected = items.some((p) => p.id === current.current.project) ? current.current.project : items[0]?.id ?? ''
      current.current.project = selected
      setProjectId(selected)
    }).catch((reason) => {
      if (!active) return
      fail(reason)
      setToken('')
      sessionStorage.removeItem('thesys-token')
    }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [token, fail])

  useEffect(() => {
    if (!projectId || !token) return
    let active = true
    const refresh = () => { if (active) void reload().catch((reason) => { if (active) fail(reason) }) }
    refresh()
    const interval = window.setInterval(refresh, projectHasWork ? 3300 : 12000)
    return () => { active = false; window.clearInterval(interval) }
  }, [reload, projectId, token, projectHasWork, fail])

  useEffect(() => {
    if (!runId || (tab !== 'audit' && tab !== 'analysis')) return
    let active = true
    const refresh = () => { if (active) void reloadReport().catch((reason) => { if (active) fail(reason) }) }
    refresh()
    const interval = reportNeedsPolling ? window.setInterval(refresh, 3800) : undefined
    return () => { active = false; window.clearInterval(interval) }
  }, [runId, tab, reportNeedsPolling, reloadReport, fail])

  function chooseProject(id: string) {
    current.current.project = id
    current.current.run = ''
    setSource(undefined); setDocumentSource(undefined)
    setProjectId(id); setRunId(''); setReport(undefined); setDocuments([]); setRuns([]); setError(''); setTab('overview')
  }

  async function makeProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const name = new FormData(event.currentTarget).get('name')
    try {
      const created = await json<Project>('/projects', token, 'POST', {name})
      setProjects((old) => [...old, created])
      chooseProject(created.id)
      setNewProject(false)
    } catch (reason) { fail(reason) }
  }

  function openRun(id: string, destination: 'audit' | 'analysis' = 'audit') {
    if (current.current.project !== projectId) return
    current.current.run = id
    setRunId(id); setReport(undefined); setTab(destination)
  }

  function closeRun() {
    current.current.run = ''
    setRunId('')
    setReport(undefined)
  }

  async function showThesis(finding: ThesisLocation) {
    const doc = documents.find((item) => item.id === finding.location.document)
    if (doc?.format === 'pdf') {
      setSource({name: doc.name, document: doc.id, page: finding.location.page, quote: finding.quote})
      return
    }
    try {
      const page = await json<{text: string}>('/documents/' + finding.location.document + '/pages/' + finding.location.page, token)
      if (current.current.project !== projectId) return
      setDocumentSource({name: doc?.name ?? 'Material analisado', text: page.text, page: finding.location.page, chat: tab === 'analysis'})
    } catch (reason) { fail(reason) }
  }

  async function openChatSource(item: Source) {
    if (!item.format || item.format === 'pdf') { setSource(item); return }
    try {
      const page = await json<{text: string}>('/documents/' + item.document + '/pages/' + item.page, token)
      if (current.current.project === projectId) setDocumentSource({name: item.name, text: page.text, page: item.page, chat: true})
    } catch (reason) { fail(reason) }
  }

  if (!token || loading) return <main className="signin-page"><div className="signin panel">
    <Mark/><h1>Thesys</h1><p>Entre no seu espaço de pesquisa.</p>
    {error && <p className="notice error" role="alert">{error}</p>}
    <form onSubmit={(event) => {
      event.preventDefault()
      const value = String(new FormData(event.currentTarget).get('token') ?? '').trim()
      sessionStorage.setItem('thesys-token', value); setError(''); setLoading(true); setToken(value)
    }}>
      <label>Token de acesso<input autoComplete="current-password" name="token" type="password" required autoFocus/></label>
      <button className="primary" disabled={loading}>{loading ? 'Verificando…' : 'Entrar'}<ArrowRight size={17}/></button>
    </form>
  </div></main>

  const onTool = toolTabs.some((item) => item.key === tab)
  const chatOpen = Boolean(project && tab === 'chat')
  const standardRuns = runs.filter((run) => run.scope.mode !== 'analysis')
  const analysisRuns = runs.filter((run) => run.scope.mode === 'analysis')
  function navigate(target: Tab) {
    if (target !== tab && (target === 'analysis' || tab === 'analysis')) closeRun()
    setTab(target); setError('')
  }
  return <div className={chatOpen ? 'workspace workspace-chat' : 'workspace'}>
    <aside className="sidebar">
      <div className="brand"><Mark/><strong>Thesys</strong></div>
      <div className="project-select">
        <label htmlFor="project">Projeto</label>
        <div className="select-wrap"><select id="project" value={projectId} onChange={(event) => chooseProject(event.target.value)}>
          {!project && <option value="">Selecione um projeto</option>}
          {projects.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
        </select><ChevronDown size={16}/></div>
        <button className="new-project" onClick={() => setNewProject(true)}><Plus size={16}/> Novo projeto</button>
      </div>
      <nav aria-label="Área de trabalho">{primaryTabs.map(({key, label, icon: Icon}) =>
        <button key={key} className={key === tab || (key === 'chat' && tab === 'analysis') ? 'nav-active' : ''}
          aria-current={key === tab || (key === 'chat' && tab === 'analysis') ? 'page' : undefined}
          onClick={() => navigate(key)}><Icon size={19}/><span>{label}</span></button>)}
        <details className="nav-tools" open={onTool || undefined}>
          <summary><Wrench size={18}/><span>Ferramentas</span><ChevronDown size={14}/></summary>
          {toolTabs.map(({key, label, icon: Icon}) =>
            <button key={key} className={key === tab ? 'nav-active' : ''} aria-current={key === tab ? 'page' : undefined}
              onClick={() => navigate(key)}><Icon size={17}/><span>{label}</span></button>)}
        </details>
      </nav>
      <AnalysisLegend/>
      <div className="sidebar-bottom">
        <button className={tab === 'settings' ? 'nav-active' : ''} aria-current={tab === 'settings' ? 'page' : undefined}
          onClick={() => navigate('settings')}><Settings2 size={17}/> Configurações</button>
        <button onClick={() => { sessionStorage.removeItem('thesys-token'); setToken(''); chooseProject(''); setProjects([]) }}><LogOut size={17}/> Sair</button>
      </div>
    </aside>
    <main className="main">
      <div className={chatOpen ? 'content content-chat' : 'content'}>
        {error && <div className="notice error" role="alert">{error}<button className="icon" onClick={() => setError('')} aria-label="Fechar aviso"><X size={16}/></button></div>}
        {newProject && <Panel title="Novo projeto" action={<button className="icon" onClick={() => setNewProject(false)} aria-label="Fechar"><X size={18}/></button>}>
          <form className="inline-form" onSubmit={makeProject}><label>Nome do projeto<input name="name" maxLength={100} required autoFocus/></label><button className="primary">Criar projeto</button></form>
        </Panel>}
        {tab === 'tutorial' ? <Tutorial/>
        : !project ? <section className="empty large"><Mark/><h1>Seu espaço de pesquisa</h1><p>Crie um projeto para organizar suas fontes e auditar a tese.</p><button className="primary" onClick={() => setNewProject(true)}><Plus size={17}/> Criar projeto</button></section>
        : tab === 'overview' ? <Overview project={project} documents={documents} runs={standardRuns} go={navigate} openRun={openRun}
          startAudit={() => { closeRun(); navigate('audit') }}/>
        : tab === 'library' ? <Library key={projectId} project={project} documents={documents} token={token} refresh={reload} fail={fail} open={setSource}
          compare={() => navigate('revisions')}/>
        : tab === 'chat' ? <Chat key={projectId} project={project} token={token} fail={fail} open={openChatSource}
          analysisMode={() => navigate('analysis')}/>
        : tab === 'analysis' ? <>
          <ResearchModes analysis select={(analysis) => navigate(analysis ? 'analysis' : 'chat')}/>
          {runId ? <Audits key={runId} project={project} documents={documents} runs={analysisRuns} report={report} runId={runId} token={token}
            choose={(id) => openRun(id, 'analysis')} back={closeRun} refresh={reload} refreshReport={reloadReport}
            open={openChatSource} showThesis={showThesis} fail={fail} consentSettings={() => navigate('settings')}/>
          : <><ComparisonMode key={projectId} project={project} documents={documents} token={token} refresh={reload}
            open={(id) => openRun(id, 'analysis')} settings={() => navigate('settings')} fail={fail}/>
            {analysisRuns.length > 0 && <Panel title="Análises anteriores"><RunList runs={analysisRuns} documents={documents}
              choose={(id) => openRun(id, 'analysis')}/></Panel>}</>}
        </>
        : tab === 'style' ? <StyleAnalysis key={projectId} projectId={projectId} token={token} documents={documents} open={setSource}/>
        : tab === 'revisions' ? <RevisionComparison key={projectId} projectId={projectId} token={token} documents={documents} open={setSource}/>
        : tab === 'settings' ? <Settings project={project} token={token} fail={fail} update={(updated) => setProjects((old) => old.map((p) => p.id === updated.id ? updated : p))}
          remove={() => { const remaining = projects.filter((item) => item.id !== projectId); setProjects(remaining); chooseProject(remaining[0]?.id ?? '') }}/>
        : <Audits key={projectId} project={project} documents={documents} runs={standardRuns} report={report} runId={runId} token={token}
          choose={openRun} back={closeRun} refresh={reload} refreshReport={reloadReport}
          open={setSource} showThesis={showThesis} fail={fail} consentSettings={() => navigate('settings')}/>}
      </div>
    </main>
    {source && <Suspense fallback={<div className="loading-toast" role="status">Abrindo evidência…</div>}>
      <PdfViewer source={source} token={token} close={() => setSource(undefined)}/></Suspense>}
    {documentSource && <dialog ref={(element) => { if (element && !element.open) element.showModal() }} onCancel={() => setDocumentSource(undefined)} aria-label={documentSource.chat ? 'Trecho da fonte' : 'Trecho da tese'}>
      <div className="dialog-header"><div><h2>{documentSource.name}</h2><p>{documentSource.chat ? 'Trecho' : 'Página'} {documentSource.page}</p></div>
      <button className="icon" aria-label="Fechar" onClick={() => setDocumentSource(undefined)}><X size={20}/></button></div>
      <pre className="text-preview">{documentSource.text}</pre>
    </dialog>}
  </div>
}

function Overview({project, documents, runs, go, openRun, startAudit}: {
  project: Project; documents: Document[]; runs: Run[]; go: (tab: Tab) => void; openRun: (id: string) => void; startAudit: () => void
}) {
  const theses = documents.filter((item) => item.kind === 'thesis' && item.status === 'ready').length
  const next = theses ? project.consent ? 'audit' : 'settings' : 'library'
  return <>
    <div className="page-heading project-heading"><div><h1>{project.name}</h1>
      <p>{theses ? project.consent ? 'Selecione uma tese e delimite o escopo da auditoria.' : 'Autorize o envio de trechos para iniciar uma auditoria.'
        : 'Importe a tese e os artigos que servirão de evidência.'}</p></div>
      <button className="primary" onClick={next === 'audit' ? startAudit : () => go(next)}>
        {next === 'library' ? <Upload size={17}/> : next === 'settings' ? <LockKeyhole size={17}/> : <ScanText size={17}/>}
        {next === 'library' ? 'Importar documentos' : next === 'settings' ? 'Revisar consentimento' : 'Nova auditoria'}
      </button></div>
    <div className="cards">
      <div className="metric"><LibraryBig size={21}/><span>Artigos disponíveis</span><strong>{documents.filter((d) => d.kind === 'article' && d.status === 'ready').length}</strong></div>
      <div className="metric"><FileText size={21}/><span>Versões da tese</span><strong>{theses}</strong></div>
      <div className="metric"><ScanText size={21}/><span>Auditorias concluídas</span><strong>{runs.filter((run) => run.status === 'completed').length}</strong></div>
    </div>
    <Panel title="Auditorias recentes" action={<button className="secondary" onClick={() => go('audit')}>Abrir auditorias <ArrowRight size={15}/></button>}>
      {runs.length ? <RunList runs={runs.slice(0, 5)} documents={documents} choose={openRun}/> : <div className="empty"><ScanText size={30}/><h3>Nenhuma auditoria iniciada</h3><p>Importe sua tese e os artigos que deseja conferir.</p></div>}
    </Panel>
  </>
}

type Fail = (reason: unknown) => void
const maxBatchPdfs = 100
const searchForm = (value: string) => value.toLocaleLowerCase('pt-BR').normalize('NFD').replace(/\p{M}/gu, '')

function Library({project, documents, token, refresh, fail, open, compare}: {
  project: Project; documents: Document[]; token: string; refresh: () => Promise<void>; fail: Fail; open: (source: Source) => void
  compare: () => void
}) {
  const [filter, setFilter] = useState('')
  const [kind, setKind] = useState('article')
  const [message, setMessage] = useState('')
  const [entryMode, setEntryMode] = useState<'pdf' | 'text'>('pdf')
  const [shownKind, setShownKind] = useState<'all' | 'article' | 'thesis'>('all')
  const [busy, setBusy] = useState(false)
  const [fileCount, setFileCount] = useState(0)
  const [editing, setEditing] = useState<string>()
  const pendingPdfs = documents.filter((doc) => doc.format === 'pdf' && ['queued', 'running'].includes(doc.status)).length
  const tooManyFiles = fileCount > maxBatchPdfs
  const query = searchForm(filter.trim())
  const options = documents.filter((doc) => (shownKind === 'all' || doc.kind === shownKind) &&
    searchForm([doc.name, doc.metadata.title, doc.metadata.authors, doc.metadata.doi, doc.metadata.year].join(' ')).includes(query))

  async function importDocs(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || pendingPdfs || tooManyFiles) return
    const form = event.currentTarget
    const data = new FormData(form)
    setBusy(true); setMessage('')
    try {
      const result = await uploadFiles(project.id, '/projects/' + project.id + '/documents', token, data,
        (sent, total) => setMessage(`${sent}/${total} arquivos enviados.`))
      const failures = result.filter((doc) => doc.error)
      const duplicates = result.filter((doc) => doc.duplicate).length
      const accepted = result.length - failures.length - duplicates
      const summary = `${accepted} na fila · ${duplicates} ${duplicates === 1 ? 'duplicado' : 'duplicados'} · `
        + `${failures.length} ${failures.length === 1 ? 'recusado' : 'recusados'}`
      setMessage([summary, ...failures.map((doc) => doc.name + ' · ' + doc.error)].join('\n'))
      form.reset()
      setFileCount(0)
      await refresh()
    } catch (reason) { fail(reason); await refresh().catch(() => undefined) }
    finally { setBusy(false) }
  }

  return <>
    <div className="page-heading"><div><h1>Biblioteca</h1></div>
      {documents.filter((item) => item.kind === 'thesis' && item.status === 'ready').length >= 2 &&
        <button className="secondary" onClick={compare}><GitCompareArrows size={17}/> Comparar versões</button>}
    </div>
    <Panel title="Adicionar documentos">
      <div className="mode-select" role="group" aria-label="Forma de importação">
        <button className="secondary" aria-pressed={entryMode === 'pdf'} disabled={busy} onClick={() => setEntryMode('pdf')}>Arquivos PDF</button>
        <button className="secondary" aria-pressed={entryMode === 'text'} disabled={busy} onClick={() => { setEntryMode('text'); setFileCount(0) }}>Colar texto da tese</button>
      </div>
      {entryMode === 'pdf' ?
        <form className="stack" onSubmit={importDocs}>
          <label>Tipo de documento<select name="kind" value={kind} disabled={busy || pendingPdfs > 0} onChange={(e) => setKind(e.target.value)}><option value="article">Artigos científicos</option><option value="thesis">Tese</option></select></label>
          <label>Arquivos PDF<input type="file" name="files" accept=".pdf,application/pdf" multiple required
            disabled={busy || pendingPdfs > 0} aria-invalid={tooManyFiles} aria-describedby="upload-limit"
            onChange={(event) => setFileCount(event.currentTarget.files?.length ?? 0)}/></label>
          <small id="upload-limit">Até {maxBatchPdfs} PDFs por lote.</small>
          {tooManyFiles && <p className="notice error" role="alert">Selecione até {maxBatchPdfs} PDFs. Você selecionou {fileCount}.</p>}
          {pendingPdfs > 0 && <p className="notice" role="status">
            {pendingPdfs} {pendingPdfs === 1 ? 'PDF pendente' : 'PDFs pendentes'}. Aguarde o processamento para enviar outro lote.
          </p>}
          <button className="primary" disabled={busy || pendingPdfs > 0 || tooManyFiles}>
            <Upload size={16}/>{busy ? 'Enviando…' : 'Importar PDFs'}
          </button>
        </form>
      :
        <form className="stack" onSubmit={async (e) => {
          e.preventDefault(); const form = e.currentTarget; const data = new FormData(form)
          setBusy(true); setMessage('')
          try {
            const saved = await json<Document & {duplicate?: boolean}>('/projects/' + project.id + '/text', token, 'POST', Object.fromEntries(data))
            setMessage(saved.duplicate ? 'Este trecho já está na biblioteca.' : 'Trecho adicionado à fila.')
            form.reset(); await refresh()
          }
          catch (reason) { fail(reason) }
          finally { setBusy(false) }
        }}>
          <label>Título<input name="name" maxLength={180} required/></label>
          <label>Texto<textarea name="text" rows={3} maxLength={300000} required/></label>
          <button className="secondary" disabled={busy}><Plus size={16}/> Adicionar à biblioteca</button>
        </form>
      }
      {message && <p className="notice upload-message" role="status">{message}</p>}
    </Panel>
    <Panel title="Documentos" action={<div className="library-filters"><select aria-label="Filtrar por tipo" value={shownKind}
      onChange={(e) => setShownKind(e.target.value as 'all' | 'article' | 'thesis')}>
      <option value="all">Todos</option><option value="article">Artigos</option><option value="thesis">Teses</option>
    </select><input aria-label="Pesquisar documentos" placeholder="Pesquisar documentos" value={filter} onChange={(e) => setFilter(e.target.value)}/></div>}>
      {!options.length ? <div className="empty"><LibraryBig size={26}/><h3>{filter || shownKind !== 'all' ? 'Nenhum resultado' : 'Nenhum documento importado'}</h3></div>
        : <div className="list">{options.map((doc) => <div className="entry" key={doc.id}>
          <div className="entry-row"><FileText size={19}/><div className="entry-content"><strong>{doc.metadata.title || doc.name}</strong>
            <p>{doc.kind === 'article' ? 'Artigo' : doc.kind === 'thesis' ? 'Tese' : 'Material de análise'}{doc.metadata.year ? ' · ' + doc.metadata.year : ''}{doc.metadata.pages ? ' · ' + doc.metadata.pages + ' pág.' : ''}</p>
            {Boolean(doc.metadata.review_pages?.length) && <p>Revisar extração nas páginas {doc.metadata.review_pages?.join(', ')}.</p>}
            {doc.error && <p role="status">{doc.error}</p>}</div>
            {status(doc.status)}
          </div>
          <div className="entry-actions">
            {doc.status === 'ready' && doc.format === 'pdf' && <button className="text-button" onClick={() => open({document: doc.id, page: 1, name: doc.name})}>Abrir PDF <ArrowUpRight size={14}/></button>}
            {doc.status === 'ready' && doc.kind === 'article' && <button className="text-button" onClick={() => setEditing(editing === doc.id ? undefined : doc.id)}>Editar metadados</button>}
            {doc.status === 'failed' && <button className="secondary" onClick={async () => {
              try { await json('/documents/' + doc.id + '/reprocess', token, 'POST'); await refresh() } catch (reason) { fail(reason) }
            }}>Reprocessar</button>}
          </div>
          {doc.status === 'ready' && doc.kind === 'article' && doc.metadata.doi &&
            <DoiCheck key={doc.metadata.doi} documentId={doc.id} doi={doc.metadata.doi} token={token}/>}
          {editing === doc.id && <form className="stack metadata" onSubmit={async (e) => {
            e.preventDefault(); const values = new FormData(e.currentTarget)
            try {
              await json('/documents/' + doc.id + '/metadata', token, 'PATCH', {
                title: values.get('title'), authors: values.get('authors'), year: Number(values.get('year')) || null, doi: values.get('doi') || null,
              }); setEditing(undefined); await refresh()
            } catch (reason) { fail(reason) }
          }}>
            <label>Título<input name="title" defaultValue={doc.metadata.title || doc.name} required/></label>
            <div className="columns"><label>Autores<input name="authors" defaultValue={doc.metadata.authors}/></label>
              <label>Ano<input name="year" type="number" min="1000" max="2200" defaultValue={doc.metadata.year}/></label></div>
            <label>DOI<input name="doi" defaultValue={doc.metadata.doi}/></label>
            <button className="secondary">Salvar metadados</button>
          </form>}
        </div>)}</div>}
    </Panel>
  </>
}

function RunList({runs, documents, choose}: {runs: Run[]; documents: Document[]; choose: (id: string) => void}) {
  return <div className="list">{runs.map((run) => <button className="entry-row run-row" key={run.id} onClick={() => choose(run.id)}>
    <ScanText size={19}/><span className="entry-content"><strong>{documents.find((doc) => doc.id === run.document)?.name ?? 'Auditoria'}</strong>
      <span>{run.scope.chapter || 'Escopo da tese'} · {run.next_part}/{run.total} trechos</span></span>{status(run.status)}<ArrowRight size={16}/>
  </button>)}</div>
}

function auditPayload(form: HTMLFormElement) {
  return Object.fromEntries([...new FormData(form)].filter(([, value]) => value !== '').map(([key, value]) =>
    [key, ['first', 'last', 'paragraph_first', 'paragraph_last'].includes(key) ? Number(value) : value]))
}

function Audits({project, documents, runs, report, runId, token, choose, back, refresh, refreshReport, open, showThesis, fail, consentSettings}: {
  project: Project; documents: Document[]; runs: Run[]; report?: Report; runId: string; token: string
  choose: (id: string) => void; back: () => void; refresh: () => Promise<void>; refreshReport: () => Promise<void>
  open: (source: Source) => void; showThesis: (finding: ThesisLocation) => void; fail: Fail; consentSettings: () => void
}) {
  const [filter, setFilter] = useState<Verdict | ''>('')
  const [pendingOnly, setPendingOnly] = useState(false)
  const [scopePreview, setScopePreview] = useState<AuditPreview>()
  const [busy, setBusy] = useState(false)
  const submission = useRef<{payload: string; id: string} | undefined>(undefined)
  const theses = documents.filter((doc) => doc.kind === 'thesis' && doc.status === 'ready')
  const articles = documents.filter((doc) => doc.kind === 'article' && doc.status === 'ready')
  const visibleFindings = report?.results.filter((row) => (!filter || row.verdict === filter) &&
    (!pendingOnly || (row.needs_review && !row.review))) ?? []
  const comparison = report?.scope.mode === 'analysis'
  async function download(format: 'csv' | 'json') {
    const response = await request('/audits/' + runId + '/export/' + format, token)
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url; link.download = 'thesys-' + runId + '.' + format; link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  if (runId && !report) return <div className="notice" role="status">Carregando auditoria…</div>
  if (report && runId) return <>
    <button className="text-button back" onClick={() => { setFilter(''); setPendingOnly(false); back() }}><ArrowLeft size={16}/> {comparison ? 'Todas as análises' : 'Todas as auditorias'}</button>
    <div className="page-heading"><div><h1>{comparison ? 'Relatório de análise' : 'Relatório de auditoria'}</h1>
      <p>{documents.find((doc) => doc.id === report.document)?.name} · {report.corpus_size} {comparison ? 'fontes selecionadas' : 'artigos no corpus'}</p></div>{status(report.status)}</div>
    {comparison ? <Panel title="Cobertura da análise">
      <div className="stack">
        <p>{report.pages_processed}/{report.pages_in_scope} páginas do material processadas · {report.scope.source_pages} páginas das fontes selecionadas</p>
        <p>{report.next_part * (report.scope.source_batches ?? 0)}/{report.total * (report.scope.source_batches ?? 0)} comparações de blocos concluídas</p>
        <ul>{report.sources?.map((item) => <li key={item.id}>{item.name} · {item.pages} pág.</li>)}</ul>
        {report.comparison && <><p><strong>Classificação geral</strong> <VerdictBadge verdict={report.comparison.verdict}/></p>
          <ConfidenceNote confidence={report.comparison.confidence}/></>}
      </div>
    </Panel> : <div className="cards">
      <div className="metric"><span>Fidelidade às fontes</span><strong>{percent(report.metrics.iff)}</strong><small>{report.metrics.verified} afirmações no denominador</small></div>
      <div className="metric"><span>Cobertura de verificação</span><strong>{percent(report.metrics.coverage)}</strong><small>{report.metrics.verified} de {report.metrics.total} afirmações</small></div>
      <div className="metric"><span>Páginas processadas</span><strong>{report.pages_processed}/{report.pages_in_scope}</strong><small>{report.pending_review} pendências de revisão</small></div>
    </div>}
    <Panel title="Progresso e escopo" description={report.scope.chapter || 'Intervalo selecionado da tese'}>
      <div className="stack progress-panel">
        <progress value={report.next_part} max={report.total || 1} aria-label="Progresso da auditoria"/>
        <p>{report.next_part} de {report.total} trechos processados · Páginas {report.scope.first} a {Math.min(report.scope.last, documents.find((item) => item.id === report.document)?.metadata.pages ?? report.scope.last)}{report.model ? ' · ' + report.model : ''}</p>
        <p aria-label="Consumo da auditoria">
          {report.usage.calls} chamadas · {report.usage.input.toLocaleString('pt-BR')} tokens de entrada · {report.usage.output.toLocaleString('pt-BR')} de saída ·
          {' '}{report.usage.cost_usd.toLocaleString('pt-BR', {style: 'currency', currency: 'USD', maximumFractionDigits: 6})} registrados
          {report.usage.unconfirmed_calls > 0 && ` · ${report.usage.unconfirmed_calls} chamadas com consumo pendente`}
        </p>
        {report.error && <p className="notice" role="status">{report.error}</p>}
        <div className="button-row">
          {(['running', 'queued', 'paused', 'failed', 'cancelled'] as string[]).includes(report.status) &&
            (report.status === 'paused' ? ['cancel', 'resume'] : [['running', 'queued'].includes(report.status) ? 'cancel' : 'resume']).map((action) =>
            <button className="secondary" key={action} onClick={async () => {
              try { await json('/audits/' + runId + '/' + action, token, 'POST'); await refreshReport() } catch (reason) { fail(reason) }
            }}>{action === 'cancel' ? 'Cancelar' : 'Retomar'}</button>)}
          <button className="secondary" onClick={() => void download('csv').catch(fail)}><ArrowDownToLine size={16}/> CSV</button>
          <button className="secondary" onClick={() => void download('json').catch(fail)}><ArrowDownToLine size={16}/> JSON</button>
        </div>
      </div>
    </Panel>
    {!!report.literal_check?.checked_parts && <Panel title="Coincidências literais">
      {report.literal_check.matches.length ? <div className="findings">{report.literal_check.matches.map((overlap) =>
        <LiteralRisk key={`${overlap.location?.page}-${overlap.location?.start}`} overlap={overlap} open={open} showThesis={showThesis}/>)}</div>
        : <p className="notice">Nenhuma coincidência de 15 palavras encontrada nos artigos indexados que foram examinados.</p>}
    </Panel>}
    <Panel title={comparison ? 'Trechos analisados' : 'Afirmações'} action={<select aria-label="Filtrar por classe" value={filter} onChange={(e) => setFilter(e.target.value as Verdict | '')}>
      <option value="">Todas as classes</option>{classes.map((value) => <option key={value}>{value}</option>)}</select>}>
      <div className="distribution">{classes.map((value) => <button data-analysis={value} aria-pressed={filter === value} key={value} onClick={() => setFilter(filter === value ? '' : value)}>
        {value} <strong>{report.metrics.counts[value]}</strong></button>)}</div>
      <label className="toggle"><input type="checkbox" checked={pendingOnly} onChange={(event) => setPendingOnly(event.target.checked)}/> Somente pendências de revisão</label>
      {!visibleFindings.length && <div className="empty"><h3>{comparison ? 'Nenhum trecho neste filtro' : 'Nenhuma afirmação neste filtro'}</h3></div>}
      <div className="findings">{visibleFindings.map((row) => <div className="finding" key={row.claim_id} data-analysis={row.verdict}>
        <div className="finding-head"><VerdictBadge verdict={row.verdict}/><small>{row.assessment} · gravidade {row.severity}</small></div>
        <h3>{row.claim}</h3><p><strong>Justificativa</strong> {row.rationale}</p>
        {row.confidence && <ConfidenceNote confidence={row.confidence}/>}
        <button className="text-button" onClick={() => showThesis(row)}>{comparison ? 'Trecho analisado' : 'Trecho da tese'} · p. {row.location.page}<ArrowUpRight size={14}/></button>
        {row.evidence.map((evidence, i) => <div className="citation" key={i}><blockquote>{evidence.quote}</blockquote><SourceLink source={evidence} open={open}/></div>)}
        {row.review?.evidence && <div className="citation">
          <strong>Evidência da revisão humana</strong>
          <blockquote>{row.review.evidence.quote}</blockquote><SourceLink source={row.review.evidence} open={open}/>
        </div>}
        <p><strong>Orientação</strong> {row.recommendation}</p>
        {row.issue_types.length > 0 && <p><strong>Ocorrências</strong> {row.issue_types.join(', ')}</p>}
        {!!row.numbers_to_review?.length && <p><strong>Números a conferir</strong> {row.numbers_to_review.join(', ')}</p>}
        {row.complementary.length > 0 && <div className="support"><strong>Leituras complementares</strong>{row.complementary.map((item) => <SourceLink key={item.document} source={item} open={open}/>)}</div>}
        <details><summary>{row.review ? <>Revisado · <VerdictBadge verdict={row.review.verdict}/></> : 'Registrar revisão humana'}</summary>
          <form className="stack" onSubmit={async (event) => {
            event.preventDefault(); const data = new FormData(event.currentTarget)
            const document = data.get('document')
            const page = data.get('page')
            const quote = data.get('quote')
            const evidence = (document || page || quote) ? {document, page: Number(page), quote} : null
            try {
              await json('/audits/' + runId + '/results/' + row.claim_id + '/review', token, 'PUT',
                {verdict: data.get('verdict'), note: data.get('note'), evidence})
              await refreshReport()
            }
            catch (reason) { fail(reason) }
          }}>
            <label>Classificação<select name="verdict" defaultValue={row.review?.verdict ?? row.verdict}>{classes.map((value) =>
              <option key={value}>{value}</option>)}</select></label>
            <label>Nota de revisão<textarea name="note" required maxLength={1000} defaultValue={row.review?.note}/></label>
            {articles.length > 0 && <details open={!!row.review?.evidence || !row.evidence.length}>
              <summary>Registrar evidência literal da biblioteca</summary>
              <div className="stack">
                <label>Artigo<select name="document" aria-label="Artigo" defaultValue={row.review?.evidence?.document ?? ''}>
                  <option value="">Selecione um artigo</option>
                  {articles.map((article) => <option key={article.id} value={article.id}>{article.metadata.title || article.name}</option>)}
                </select></label>
                <label>Página física do artigo<input type="number" name="page" min={1} max={1500} defaultValue={row.review?.evidence?.page}/></label>
                <label>Trecho literal<textarea name="quote" rows={2} maxLength={1800} defaultValue={row.review?.evidence?.quote}/></label>
              </div>
            </details>}
            <button className="secondary">Salvar revisão</button>
          </form>
        </details>
      </div>)}</div>
    </Panel>
  </>
  return <>
    <div className="page-heading"><div><h1>Auditorias</h1><p>Compare as afirmações da tese com as fontes citadas.</p></div></div>
    <Panel title="Nova auditoria" description="Selecione a tese e o escopo que deseja verificar.">
      {!project.consent && <div className="notice button-row">
        <span>Autorize o envio de trechos para auditar.</span>
        <button className="text-button" onClick={consentSettings}>Revisar consentimento <ArrowRight size={15}/></button>
      </div>}
      {!theses.length && <p className="notice">Importe uma tese e aguarde a extração na biblioteca.</p>}
      <form className="stack" onChange={() => setScopePreview(undefined)} onSubmit={async (e) => {
        e.preventDefault()
        const form = e.currentTarget
        const preview = (e.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'preview'
        const body = JSON.stringify(auditPayload(form))
        const path = '/projects/' + project.id + '/audits'
        setBusy(true)
        try {
          if (preview) {
            const response = await request(path + '/preview', token, {method: 'POST', body})
            const plan = await response.json() as AuditPreview
            if (JSON.stringify(auditPayload(form)) === body) setScopePreview(plan)
          } else {
            const attempt = submission.current?.payload === body ? submission.current : {payload: body, id: crypto.randomUUID()}
            submission.current = attempt
            const response = await request(path, token, {method: 'POST', body, headers: {'Idempotency-Key': attempt.id}})
            const run = await response.json() as Run
            submission.current = undefined
            choose(run.id)
            await refresh()
          }
        }
        catch (reason) { fail(reason) } finally { setBusy(false) }
      }}>
        <label>Tese<select name="document" aria-label="Tese" required defaultValue=""><option value="" disabled>Selecione uma tese</option>{theses.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <div className="columns"><label>Página inicial<input type="number" name="first" min={1} max={1500} placeholder="1"/></label>
          <label>Página final<input type="number" name="last" min={1} max={1500} placeholder="Última página"/></label></div>
        <details>
          <summary>Mais opções de escopo</summary>
          <div className="stack">
            <label>Capítulo<input name="chapter" maxLength={120} placeholder="Título na tese"/></label>
            <div className="columns"><label>Parágrafo inicial<input type="number" name="paragraph_first" min={1} placeholder="1"/></label>
              <label>Parágrafo final<input type="number" name="paragraph_last" min={1} placeholder="Último parágrafo"/></label></div>
            <label>Referências adicionais<textarea name="bibliography" rows={2} placeholder="Cole a bibliografia quando ela não estiver no documento."/></label>
            <label>Contexto<textarea name="context" rows={2} maxLength={800} placeholder="Descreva o trecho quando as referências estiverem ausentes."/></label>
          </div>
        </details>
        {scopePreview && <div className="stack notice" role="status">
          <strong>{scopePreview.parts} {scopePreview.parts === 1 ? 'trecho' : 'trechos'} em {scopePreview.pages} {scopePreview.pages === 1 ? 'página' : 'páginas'} · {scopePreview.corpus_size} no corpus</strong>
          <span>Sem reaproveitamento, a extração normalmente usa uma chamada por trecho. Julgamentos e novas tentativas podem acrescentar chamadas.</span>
          {scopePreview.review_pages.length > 0 && <span>Páginas marcadas para revisão da extração: {scopePreview.review_pages.join(', ')}.</span>}
          {!scopePreview.has_references && <span>Preencha as referências ou informe o contexto antes de iniciar.</span>}
          {!scopePreview.model && <span>O servidor ainda precisa de um modelo de linguagem configurado.</span>}
          {scopePreview.citation_check && <details>
            <summary>Citações identificadas na prévia</summary>
            <div className="stack">
              <span>{scopePreview.citation_check.counts.located} localizadas · {scopePreview.citation_check.counts.missing} sem correspondência no corpus · {scopePreview.citation_check.counts.ambiguous} ambíguas</span>
              <small>Triagem local de formatos reconhecidos. Confira outras citações no documento.</small>
              {scopePreview.citation_check.truncated && <small>A prévia analisa até 200 citações distintas.</small>}
              {scopePreview.citation_check.pending.length > 0 && <ul>{scopePreview.citation_check.pending.map((item) =>
                <li key={item.citation}>{item.citation} · p. {item.pages.join(', ')} · {item.status === 'missing' ? 'sem correspondência' : 'ambígua'}</li>)}</ul>}
            </div>
          </details>}
        </div>}
        <div className="button-row">
          <button className="secondary" value="preview" disabled={busy || !theses.length}>Prévia do escopo</button>
          <button className="primary" disabled={busy || !project.consent || !theses.length}><ScanText size={17}/> Iniciar auditoria</button>
        </div>
      </form>
    </Panel>
    <Panel title="Histórico de auditorias">{runs.length ? <RunList runs={runs} documents={documents} choose={choose}/> : <div className="empty"><h3>Nenhuma auditoria iniciada</h3></div>}</Panel>
  </>
}

function ChatTurns({items, open}: {items: Conversation[]; open: (source: Source) => void}) {
  return items.map((item, i) => <div className="turn" key={i}>
    <div className="question">{item.question}</div>
    <div className="answer" data-analysis={item.response.analysis?.verdict}>
      {item.response.analysis && <VerdictBadge verdict={item.response.analysis.verdict}/>}
      <p>{item.response.analysis && <><strong>Justificativa</strong>{' '}</>}{item.response.text}</p>
      {item.response.analysis && <ConfidenceNote confidence={item.response.analysis.confidence}/>}
      {item.response.analysis?.literal_overlap && <LiteralRisk overlap={item.response.analysis.literal_overlap} open={open}/>}
      {item.response.evidence.map((evidence, j) => <div className="citation" key={j}>
        <blockquote>{evidence.quote}</blockquote><SourceLink source={evidence} open={open}/>
      </div>)}
      {!!item.response.documents?.length && <details className="chat-documents"><summary>Documentos encontrados</summary>
        <ul>{item.response.documents.map((doc) => <li key={doc.document}><SourceLink source={doc} open={open}/></li>)}</ul>
      </details>}
    </div>
  </div>)
}

function ChatArchive({path, token, open}: {path: string; token: string; open: (source: Source) => void}) {
  const [sessions, setSessions] = useState<ArchivedConversation[]>()
  const [selected, setSelected] = useState<ArchiveDetails>()
  const [opening, setOpening] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let mounted = true
    const load = async () => {
      try {
        const list = await json<ArchivedConversation[]>(path + '/archive', token)
        if (!mounted) return
        setSessions(list)
        setSelected((old) => old && list.some((item) => item.id === old.id) ? old : undefined)
      } catch (reason) {
        if (mounted) setError(reason instanceof Error ? reason.message : 'Não foi possível carregar as conversas.')
      }
    }
    void load()
    const interval = window.setInterval(load, 30_000)
    return () => { mounted = false; window.clearInterval(interval) }
  }, [path, token])

  async function browse(id: string) {
    setOpening(true)
    setError('')
    try { setSelected(await json<ArchiveDetails>(path + '/archive/' + id, token)) }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Não foi possível abrir a conversa.') }
    finally { setOpening(false) }
  }

  const date = (value: string) => new Intl.DateTimeFormat('pt-BR', {dateStyle: 'short', timeStyle: 'short'}).format(new Date(value))
  return <div className="chat-transcript chat-archive" aria-label="Conversas anteriores">
    <div className="messages">
      {error && <p className="notice error" role="alert">{error}</p>}
      {selected ? <>
        <button className="text-button" onClick={() => setSelected(undefined)}><ArrowLeft size={16}/> Todas as conversas</button>
        <div><h2>{selected.title ?? 'Conversa com fontes'}</h2><small>Disponível até {date(selected.expires_at)}</small></div>
        {selected.sources.length > 0 && <ChatSourceList sources={selected.sources} open={open}/>}
        <ChatTurns items={selected.messages} open={open}/>
      </> : <>
        <div><h2>Conversas anteriores</h2><p>As conversas e suas fontes são apagadas 30 dias após o arquivamento.</p></div>
        {!sessions && !error && <p role="status">Carregando conversas…</p>}
        {sessions?.length === 0 && <p className="notice">Nenhuma conversa arquivada.</p>}
        {Boolean(sessions?.length) && <ul className="chat-archive-list">{sessions?.map((item) =>
          <li key={item.id}><button className="run-row" disabled={opening} onClick={() => void browse(item.id)}>
            <strong>{item.title ?? 'Conversa com fontes'}</strong><small>Arquivada em {date(item.archived_at)} · Até {date(item.expires_at)}</small>
          </button></li>)}</ul>}
      </>}
    </div>
  </div>
}

function Chat({project, token, fail, open, analysisMode}: {
  project: Project; token: string; fail: Fail; open: (source: Source) => void; analysisMode: () => void
}) {
  const [items, setItems] = useState<Conversation[]>([])
  const [session, setSession] = useState('')
  const [view, setView] = useState<'current' | 'archive'>('current')
  const [question, setQuestion] = useState('')
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [loadingHistory, setLoadingHistory] = useState(true)
  const [sendError, setSendError] = useState('')
  const [archiving, setArchiving] = useState(false)
  const [showSources, setShowSources] = useState(false)
  const [sources, setSources] = useState<Document[]>([])
  const [sourceText, setSourceText] = useState('')
  const [importing, setImporting] = useState(false)
  const [pasteNotice, setPasteNotice] = useState('')
  const transcript = useRef<HTMLDivElement>(null)
  const composerInput = useRef<HTMLTextAreaElement>(null)
  const sourceMenu = useRef<HTMLDivElement>(null)
  const sourceButton = useRef<HTMLButtonElement>(null)
  const followLatest = useRef(true)
  const answerRequest = useRef<AbortController>(null)
  const busy = Boolean(pendingQuestion)
  const pendingSources = sources.some((source) => source.status === 'queued' || source.status === 'running')
  const canSend = !busy && !loadingHistory && !archiving && !importing && !pendingSources && Boolean(question.trim())
  const path = '/projects/' + project.id + '/chat'
  useEffect(() => () => { answerRequest.current?.abort() }, [])
  const readConversation = useCallback(async () => {
    const response = await request(path, token)
    return {session: response.headers.get(chatSessionHeader) ?? '', items: await response.json() as Conversation[]}
  }, [path, token])
  useEffect(() => { let active = true; void readConversation().then((conversation) => {
    if (active) { setItems(conversation.items); setSession(conversation.session) }
  }).catch((reason) => { if (active) fail(reason) }).finally(() => {
    if (active) setLoadingHistory(false)
  }); return () => { active = false } }, [readConversation, fail])
  const readSources = useCallback(async () => {
    const response = await request(path + '/sources', token, {headers: {[chatSessionHeader]: session}})
    return await response.json() as Document[]
  }, [path, token, session])
  useEffect(() => {
    if (!session) return
    let active = true
    const load = () => { void readSources().then((next) => { if (active) setSources(next) }).catch(() => undefined) }
    load()
    const poll = window.setInterval(load, pendingSources ? 1500 : 12000)
    return () => { active = false; window.clearInterval(poll) }
  }, [session, readSources, pendingSources])
  useEffect(() => {
    if (!showSources) return
    function dismissOutside(event: PointerEvent) {
      if (event.target instanceof Node && !sourceMenu.current?.contains(event.target)) setShowSources(false)
    }
    function dismissOnEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented) return
      if (sourceMenu.current?.contains(document.activeElement)) sourceButton.current?.focus()
      setShowSources(false)
    }
    document.addEventListener('pointerdown', dismissOutside)
    document.addEventListener('keydown', dismissOnEscape)
    return () => {
      document.removeEventListener('pointerdown', dismissOutside)
      document.removeEventListener('keydown', dismissOnEscape)
    }
  }, [showSources])
  useLayoutEffect(() => {
    const node = transcript.current
    if (node && followLatest.current) node.scrollTop = node.scrollHeight
  }, [items, pendingQuestion, view])

  async function startNewChat() {
    if (!session || busy || importing || archiving) return
    setArchiving(true)
    setSendError('')
    try {
      const response = await request(path + '/archive', token, {method: 'POST', headers: {[chatSessionHeader]: session}})
      const next = await response.json() as {session: string}
      setSession(next.session)
      setItems([]); setSources([]); setQuestion(''); setSourceText(''); setPasteNotice(''); setShowSources(false)
      followLatest.current = true
    } catch (reason) { fail(reason) }
    finally { setArchiving(false) }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSend) return
    const draft = question
    const sent = draft.trim()
    const controller = new AbortController()
    answerRequest.current = controller
    followLatest.current = true
    setPendingQuestion(sent)
    setQuestion('')
    setShowSources(false)
    setPasteNotice('')
    setSendError('')
    composerInput.current?.focus()
    try {
      const response = await ask(path, token, sent, session, () => {
        void readSources().then(setSources).catch(() => undefined)
      }, controller.signal)
      setItems((old) => [...old, {question: sent, response}])
    } catch (reason) {
      if (controller.signal.aborted) return
      setQuestion((latest) => latest || draft)
      setSendError(reason instanceof Error ? reason.message : 'O chat não conseguiu enviar a pergunta.')
      const current = await readConversation().catch(() => undefined)
      if (current && current.session !== session) {
        setSession(current.session); setItems(current.items); setSources([])
      }
    } finally {
      answerRequest.current = null
      setPendingQuestion('')
    }
  }

  return <section className="chat-window" aria-labelledby="chat-title">
    <header className="chat-header">
      <div className="chat-heading"><MessageSquare size={19}/><h1 id="chat-title">Chat</h1></div>
      <ResearchModes analysis={false} select={(analysis) => { if (analysis) analysisMode() }}/>
      <div className="chat-tabs" role="group" aria-label="Visualização do chat">
        <button type="button" aria-pressed={view === 'current'} onClick={() => setView('current')}>Conversa atual</button>
        <button type="button" aria-pressed={view === 'archive'} onClick={() => setView('archive')}>Conversas anteriores</button>
      </div>
      {view === 'current' && <button className="secondary chat-new" onClick={() => void startNewChat()}
        disabled={!session || busy || importing || archiving || !(items.length || sources.length)}><Plus size={16}/> Novo chat</button>}
    </header>
    {view === 'archive' ? <ChatArchive path={path} token={token} open={open}/> : <>
    <div className="chat-transcript" ref={transcript} tabIndex={0} aria-label="Histórico da conversa" onScroll={(event) => {
      const {scrollHeight, scrollTop, clientHeight} = event.currentTarget
      followLatest.current = scrollHeight - scrollTop - clientHeight < 64
    }}>
      {loadingHistory ? <p className="chat-empty" role="status">Carregando conversa…</p>
        : !items.length && !busy && <div className="chat-empty">
          <Mark/><h2>O que você quer verificar?</h2><p>Pergunte sobre os artigos da sua biblioteca.</p>
        </div>}
      <div className="messages" role="log" aria-label="Mensagens">
        <ChatTurns items={items} open={open}/>
        {busy && <div className="turn"><div className="question">{pendingQuestion}</div>
          <p className="chat-status" role="status">Buscando evidências…</p></div>}
      </div>
    </div>
    <footer className="chat-footer">
      <div className="composer">
        {sendError && <p className="notice error" role="alert">{sendError}</p>}
        {pasteNotice && <p className="notice" role="status">{pasteNotice}</p>}
        {pendingSources && <p className="chat-status" role="status">Aguardando a indexação das fontes.</p>}
        <div className="composer-box">
          <div className="source-menu" ref={sourceMenu}
            onPointerEnter={(event) => { if (event.pointerType === 'mouse') setShowSources(true) }}
            onPointerLeave={(event) => {
              const focus = document.activeElement
              if (event.pointerType === 'mouse' && (focus === sourceButton.current || !event.currentTarget.contains(focus))) setShowSources(false)
            }}
            onBlur={(event) => {
              if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) setShowSources(false)
            }}>
            <button ref={sourceButton} className="secondary composer-sources" type="button" onClick={(event) => {
              const pointer = event.nativeEvent instanceof PointerEvent ? event.nativeEvent.pointerType : ''
              setShowSources((visible) => pointer === 'mouse' || !visible)
            }} aria-expanded={showSources} aria-controls="chat-sources"><Paperclip size={16}/> Fontes</button>
            {showSources && <ChatSources key={session} project={project.id} path={path} token={token} session={session} sources={sources}
              text={sourceText} setText={setSourceText} disabled={!session || archiving} busy={importing} setBusy={setImporting}
              changed={async (close) => {
                if (close) {
                  setShowSources(false)
                  setPasteNotice('')
                  composerInput.current?.focus()
                }
                setSources(await readSources())
              }} open={open}/>}
          </div>
          <form className="composer-message" onSubmit={submit}>
            <textarea ref={composerInput} aria-label="Pergunta"
              enterKeyHint="send" value={question}
              onChange={(event) => { setQuestion(event.target.value); setPasteNotice('') }} maxLength={chatTextLimit}
              placeholder="Escreva uma pergunta…" rows={2}
              onPaste={(event) => {
                const pasted = event.clipboardData.getData('text/plain')
                const {selectionStart, selectionEnd} = event.currentTarget
                if (question.length - (selectionEnd - selectionStart) + pasted.length <= chatTextLimit) return
                event.preventDefault()
                const next = sourceText ? `${sourceText}\n\n${pasted}` : pasted
                if (next.length > chatTextLimit) {
                  setPasteNotice('O limite é de 3.000 caracteres por mensagem ou fonte colada. Divida o trecho antes de enviar.')
                  return
                }
                setSourceText(next)
                setShowSources(true)
                setPasteNotice('A colagem foi para Fontes. Adicione o texto e escreva a pergunta aqui.')
              }}
              onKeyDown={(event) => {
                if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return
                event.preventDefault()
                if (canSend && !event.repeat) event.currentTarget.form?.requestSubmit()
              }}/>
            <button className="primary composer-send" aria-label="Enviar" title="Enviar" disabled={!canSend}><Send size={18}/></button>
          </form>
        </div>
        <small className="composer-hint"><span>Enter para enviar · Shift+Enter para nova linha</span>
          <span>{question.length.toLocaleString('pt-BR')}/{chatTextLimit.toLocaleString('pt-BR')}</span></small>
      </div>
    </footer>
    </>}
  </section>
}

function Settings({project, token, fail, update, remove}: {
  project: Project; token: string; fail: Fail; update: (project: Project) => void; remove: () => void
}) {
  const [confirm, setConfirm] = useState(false)
  return <>
    <div className="page-heading"><div><h1>Configurações</h1><p>Gerencie a autorização de envio e os dados deste projeto.</p></div></div>
    <Panel title="Envio à API de linguagem" description="Trechos podem ser enviados ao provedor configurado pelo administrador.">
      <label className="toggle"><input type="checkbox" checked={Boolean(project.consent)} onChange={async (event) => {
        try { update(await json('/projects/' + project.id, token, 'PATCH', {consent: event.target.checked})) }
        catch (reason) { fail(reason) }
      }}/> Autorizo o envio dos trechos necessários para chat e auditoria.</label>
    </Panel>
    <Panel title="Excluir projeto" description="A exclusão remove documentos, dados derivados, conversas e auditorias do armazenamento ativo.">
      {confirm ? <div className="button-row">
        <button className="danger" onClick={async () => {
          try { await json('/projects/' + project.id, token, 'DELETE'); remove() } catch (reason) { fail(reason) }
        }}>Confirmar exclusão</button><button className="secondary" onClick={() => setConfirm(false)}>Cancelar</button>
      </div> : <button className="danger" onClick={() => setConfirm(true)}>Excluir projeto</button>}
    </Panel>
  </>
}

createRoot(document.getElementById('root')!).render(<App/>)

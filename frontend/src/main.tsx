import {isLibraryDocument, libraryKinds, profiles, type LibraryKind} from './client'
import {citationReasons} from './CitationCoverage'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import {
  ArrowDown, ArrowDownToLine, ArrowLeft, ArrowRight, ArrowUp, ArrowUpRight, BookOpen, ChevronDown, FileText,
  FolderOpen, GitCompareArrows, GripVertical, LibraryBig, LogOut, MessageSquare, Monitor, Moon, Paperclip, Plus, ScanText, Send, Settings2, Sun, Upload, X,
} from 'lucide-react'
import {
  ask, chatSessionHeader, citationOrigins, classes, json, maxLibraryPdfs, request, uploadFiles, type ArchiveDetails, type ArchivedConversation,
  type CitationOrigin,
  type ChatAction, type Confidence, type Conversation, type Document, type Finding, type LiteralOverlap, type Project, type Report,
  type ProviderStatus, type Run, type Source, type UploadResult, type Verdict,
} from './client'
import './style.css'
import { StyleResults } from './StyleAnalysis'
import { RevisionComparison } from './RevisionComparison'
import { DoiCheck } from './DoiCheck'
import { ChatSourceList, ChatSources, chatTextLimit } from './ChatSources'
import { Tutorial } from './Tutorial'
import { AnalysisLegend, VerdictBadge, plagiarismRisk, quotedOverlap } from './AnalysisLegend'
import { DeepAnalysis } from './DeepAnalysis'
import { PilotPanel } from './PilotPanel'
import { LibraryCoverage } from './CitationCoverage'

const PdfViewer = lazy(() => import('./PdfViewer'))
const stateLabels: Record<string, string> = {
  queued: 'Na fila', running: 'Em andamento', ready: 'Disponível', completed: 'Concluída',
  aguardando_provedor: 'Aguardando o provedor', retry_wait: 'Aguardando nova tentativa',
  concluida_com_pendencias: 'Concluída com pendências',
  cancelling: 'Cancelando', cancelled: 'Cancelada', paused: 'Pausada', failed: 'Falhou',
}
const activeAuditStates = ['queued', 'running', 'aguardando_provedor', 'retry_wait']
const auditStageLabels: Record<string, string> = {extracao_llm: 'Extração de afirmações', julgamento_llm: 'Verificação de afirmações'}
const overlapLabels: Record<string, string> = {
  citacao_direta_marcada: 'Citação direta com crédito',
  citacao_literal_com_credito: 'Citação com crédito. Marque a citação direta',
  linguagem_padrao: 'Linguagem padrão', coincidencia_sem_credito: 'Coincidência sem crédito',
  coincidencia_extensa: 'Coincidência extensa sem crédito',
}
const activeDocumentStates = ['queued', 'running', 'cancelling']
const primaryTabs = [
  {key: 'overview', label: 'Visão geral', icon: FolderOpen},
  {key: 'library', label: 'Biblioteca', icon: LibraryBig},
  {key: 'audit', label: 'Auditorias', icon: ScanText},
  {key: 'chat', label: 'Chat', icon: MessageSquare},
  {key: 'deep', label: 'Análise profunda', icon: ScanText},
  {key: 'tutorial', label: 'Tutorial', icon: BookOpen},
] as const
type PrimaryTab = typeof primaryTabs[number]['key']
type Tab = PrimaryTab | 'settings' | 'revisions'
const defaultTabOrder = primaryTabs.map(({key}) => key)
const primaryTabByKey = Object.fromEntries(primaryTabs.map((item) => [item.key, item])) as Record<PrimaryTab, typeof primaryTabs[number]>
type ThesisLocation = Pick<Finding, 'quote' | 'location'>
type PdfUpload = {
  progress?: {checked: number; total: number}
  message?: string
  error?: string
}

function pdfUploadSummary(result: readonly UploadResult[]) {
  const failures = result.filter((doc) => doc.error)
  const duplicates = result.filter((doc) => doc.duplicate).length
  const accepted = result.length - failures.length - duplicates
  if (duplicates > 0 && duplicates === result.length) {
    return duplicates === 1 ? 'Este PDF já está na biblioteca.' : `Os ${duplicates} PDFs selecionados já estão na biblioteca.`
  }
  const counts = `${accepted} ${accepted === 1 ? 'importado' : 'importados'} · ${duplicates} ${duplicates === 1 ? 'duplicado' : 'duplicados'} · `
    + `${failures.length} ${failures.length === 1 ? 'recusado' : 'recusados'}`
  return [counts, ...failures.map((doc) => doc.name + ' · ' + doc.error)].join('\n')
}

function Mark() { return <img className="mark" src="/thesys-logo.webp" width={44} height={44} alt=""/> }
function readTabOrder(): PrimaryTab[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem('thesys-tab-order') ?? 'null')
    if (Array.isArray(saved)) {
      return [...new Set([...saved.filter((key): key is PrimaryTab => defaultTabOrder.some((tab) => tab === key)), ...defaultTabOrder])]
    }
  } catch { /* Fall back to the default order. */ }
  return defaultTabOrder
}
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
    <span>{confidence.score === null ? 'Não estimável' : `${confidence.score}/100 · ${confidence.level} · ${confidence.method?.startsWith('calibrada') ? 'índice calibrado' : 'índice heurístico'}`}</span>
    <ul>{confidence.factors.map((factor) => <li key={factor}>{factor}</li>)}</ul>
  </div>
}

function LiteralRisk({overlap, open, showThesis}: {
  overlap: LiteralOverlap; open: (source: Source) => void; showThesis?: (finding: ThesisLocation) => void
}) {
  const location = overlap.location
  const label = overlap.type ? overlap.risk ? plagiarismRisk : 'Coincidência literal' : overlap.quoted ? quotedOverlap : plagiarismRisk
  return <div className="literal-risk" data-analysis={label}>
    <strong>{label}</strong>
    {overlap.type && <p>{overlapLabels[overlap.type]}</p>}
    <p>{overlap.words} palavras consecutivas{overlap.coverage !== undefined && ` · ${percent(overlap.coverage)} do parágrafo`}. Confira a atribuição no original.</p>
    <blockquote>{overlap.source.quote}</blockquote>
    <SourceLink source={overlap.source} open={open}/>
    {location && showThesis && <button className="text-button" onClick={() => showThesis({location, quote: overlap.excerpt})}>
      Trecho da tese · p. {location.page} <ArrowUpRight size={14}/>
    </button>}
  </div>
}
function ComplementarySources({audit, claim, token, open}: {audit: string; claim: string; token: string; open: (source: Source) => void}) {
  const [sources, setSources] = useState<Source[]>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  async function load() {
    if (sources || loading) return
    setLoading(true); setError('')
    try { setSources(await json(`/audits/${audit}/results/${claim}/complementary`, token)) }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao buscar leituras complementares.') }
    finally { setLoading(false) }
  }
  return <details onToggle={(event) => { if (event.currentTarget.open) void load() }}>
    <summary>Leituras complementares</summary>
    {loading && <p role="status">Buscando fontes…</p>}
    {error && <p role="alert">{error}</p>}
    {sources?.map((item) => <SourceLink key={item.document + item.page} source={item} open={open}/>)}
    {sources?.length === 0 && <p>Nenhuma leitura complementar encontrada.</p>}
  </details>
}

function Panel({children, title, description, action}: {children: ReactNode; title: string; description?: string; action?: ReactNode}) {
  return <section className="panel"><div className="panel-head"><div><h2>{title}</h2>{description && <p>{description}</p>}</div>{action}</div>{children}</section>
}

function useProjectRefresh(project: string, token: string, refresh: () => Promise<void>, delay: number) {
  const [failure, setFailure] = useState<{project: string; message: string}>()
  useEffect(() => {
    if (!project || !token) return
    let active = true
    let timer: number | undefined
    async function poll() {
      try {
        await refresh()
        if (active) setFailure(undefined)
      } catch (reason) {
        const message = reason instanceof Error ? reason.message : 'Não foi possível atualizar os dados.'
        if (active) setFailure({project, message})
      }
      if (active) timer = window.setTimeout(poll, delay)
    }
    void poll()
    return () => { active = false; window.clearTimeout(timer) }
  }, [project, token, refresh, delay])
  return failure?.project === project ? failure.message : undefined
}

function App() {
  const [token, setToken] = useState(sessionStorage.getItem('thesys-token') ?? '')
  const [projects, setProjects] = useState<Project[]>([])
  const [projectId, setProjectId] = useState('')
  const [tab, setTab] = useState<Tab>('overview')
  const [tabOrder, setTabOrder] = useState(readTabOrder)
  const [documents, setDocuments] = useState<Document[]>([])
  const [runs, setRuns] = useState<Run[]>([])
  const [pdfUploads, setPdfUploads] = useState<Record<string, PdfUpload>>({})
  const [runId, setRunId] = useState('')
  const [report, setReport] = useState<Report>()
  const [source, setSource] = useState<Source>()
  const [error, setError] = useState('')
  const [newProject, setNewProject] = useState(false)
  const [creatingProject, setCreatingProject] = useState(false)
  const [loading, setLoading] = useState(Boolean(token))
  const current = useRef({project: '', run: '', session: 0, documentsRequest: 0, runsRequest: 0, reportRequest: 0})
  const project = projects.find((item) => item.id === projectId)
  const [documentSource, setDocumentSource] = useState<{name: string; text: string; page: number; chat?: boolean}>()
  const reportNeedsPolling = !report || activeAuditStates.includes(report.status)
  const documentWork = documents.some((doc) => activeDocumentStates.includes(doc.status))
  const auditWork = runs.some((run) => activeAuditStates.includes(run.status))

  const fail = useCallback((failure: unknown) => {
    setError(failure instanceof Error ? failure.message : 'Não foi possível concluir a operação.')
  }, [])

  const reloadDocuments = useCallback(async () => {
    if (!projectId || !token || current.current.project !== projectId) return
    const sequence = ++current.current.documentsRequest
    const docs = await json<Document[]>('/projects/' + projectId + '/documents', token)
    if (current.current.project === projectId && current.current.documentsRequest === sequence) {
      setDocuments(docs)
    }
  }, [projectId, token])

  const reloadRuns = useCallback(async () => {
    if (!projectId || !token || current.current.project !== projectId) return
    const sequence = ++current.current.runsRequest
    const audits = await json<Run[]>('/projects/' + projectId + '/audits', token)
    if (current.current.project === projectId && current.current.runsRequest === sequence) {
      setRuns(audits)
    }
  }, [projectId, token])

  const reload = useCallback(async () => {
    await Promise.all([reloadDocuments(), reloadRuns()])
  }, [reloadDocuments, reloadRuns])
  const documentsRefreshError = useProjectRefresh(projectId, token, reloadDocuments, tab === 'library' ? 1500 : documentWork ? 3300 : 12000)
  const runsRefreshError = useProjectRefresh(projectId, token, reloadRuns, auditWork ? 3300 : 12000)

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
    if (!runId || tab !== 'audit') return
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

  async function importPdfs(fields: FormData) {
    const session = current.current.session
    const total = fields.getAll('files').length
    let confirmed: readonly UploadResult[] = []
    const updateUpload = (upload: PdfUpload) => {
      if (current.current.session === session) setPdfUploads((uploads) => ({...uploads, [projectId]: upload}))
    }
    updateUpload({progress: {checked: 0, total}})
    try {
      const result = await uploadFiles(projectId, '/projects/' + projectId + '/documents', token, fields,
        (checked, total, received) => {
          confirmed = received
          updateUpload({progress: {checked, total}})
        })
      if (current.current.session === session) await reloadDocuments().catch(() => undefined)
      updateUpload({message: pdfUploadSummary(result)})
      return true
    } catch (reason) {
      const error = reason instanceof Error ? reason.message : 'Não foi possível importar os PDFs.'
      if (confirmed.length) {
        updateUpload({error: `Envio interrompido · ${confirmed.length} de ${total} arquivos verificados. ${error}`,
          message: pdfUploadSummary(confirmed)})
      } else updateUpload({error})
      if (current.current.session === session) void reloadDocuments().catch(() => undefined)
      return false
    }
  }

  async function makeProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (creatingProject) return
    const name = String(new FormData(event.currentTarget).get('name') ?? '').trim()
    if (!name) return
    setCreatingProject(true)
    try {
      const created = await json<Project>('/projects', token, 'POST', {name})
      setProjects((old) => [...old, created])
      chooseProject(created.id)
      setNewProject(false)
    } catch (reason) { fail(reason) }
    finally { setCreatingProject(false) }
  }

  function openRun(id: string) {
    if (current.current.project !== projectId) return
    current.current.run = id
    setRunId(id); setReport(undefined); setTab('audit')
  }

  function closeRun() {
    current.current.run = ''
    setRunId('')
    setReport(undefined)
  }

  async function showThesis(finding: ThesisLocation) {
    const doc = documents.find((item) => item.id === finding.location.document)
    if (doc?.format === 'pdf') {
      setSource({name: doc.name, ...finding.location, quote: finding.quote})
      return
    }
    try {
      const page = await json<{text: string}>('/documents/' + finding.location.document + '/pages/' + finding.location.page, token)
      if (current.current.project !== projectId) return
      setDocumentSource({name: doc?.name ?? 'Material analisado', text: page.text, page: finding.location.page})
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

  const chatOpen = Boolean(project && tab === 'chat')
  const refreshError = ['overview', 'library', 'audit', 'deep', 'revisions'].includes(tab) ? documentsRefreshError : undefined
  const auditRefreshError = tab === 'overview' || tab === 'audit' ? runsRefreshError : undefined
  const articleCount = documents.filter((item) => isLibraryDocument(item) && item.status === 'ready').length
  function navigate(target: Tab) {
    if (target === 'audit' || tab === 'audit') closeRun()
    setTab(target); setError('')
    window.scrollTo(0, 0)
  }
  function reorderTabs(order: PrimaryTab[]) {
    setTabOrder(order)
    try { localStorage.setItem('thesys-tab-order', JSON.stringify(order)) }
    catch { /* The order stays active for the current page. */ }
  }
  return <div className={chatOpen ? 'workspace workspace-chat' : 'workspace'}>
    <a className="primary skip-link" href="#conteudo-principal">Pular para o conteúdo</a>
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
      <nav aria-label="Área de trabalho">{tabOrder.map((key) => {
        const {label, icon: Icon} = primaryTabByKey[key]
        return (
        <button key={key} className={key === tab ? 'nav-active' : ''} aria-current={key === tab ? 'page' : undefined}
          onClick={() => navigate(key)}><Icon size={19}/><span>{label}</span></button>
        )
      })}
      </nav>
      <AnalysisLegend/>
      <div className="sidebar-bottom">
        <button className={tab === 'settings' ? 'nav-active' : ''} aria-current={tab === 'settings' ? 'page' : undefined}
          onClick={() => navigate('settings')}><Settings2 size={17}/> Configurações</button>
        <button disabled={creatingProject} onClick={() => {
          current.current.session++
          sessionStorage.removeItem('thesys-token'); setToken(''); setNewProject(false); chooseProject(''); setProjects([]); setPdfUploads({})
        }}><LogOut size={17}/> Sair</button>
      </div>
    </aside>
    <main className="main" id="conteudo-principal" tabIndex={-1}>
      <div className={chatOpen ? 'content content-chat' : 'content'}>
        {error && <div className="notice error" role="alert">{error}<button className="icon" onClick={() => setError('')} aria-label="Fechar aviso"><X size={16}/></button></div>}
        {refreshError && <p className="notice error" role="alert">{refreshError}</p>}
        {auditRefreshError && auditRefreshError !== refreshError && <p className="notice error" role="alert">{auditRefreshError}</p>}
        {newProject && <Panel title="Novo projeto" action={<button className="icon" onClick={() => setNewProject(false)} disabled={creatingProject} aria-label="Fechar"><X size={18}/></button>}>
          <form className="inline-form" onSubmit={makeProject}>
            <label>Nome do projeto<input name="name" maxLength={100} required readOnly={creatingProject} autoFocus/></label>
            <button className="primary" disabled={creatingProject}>{creatingProject ? 'Criando…' : 'Criar projeto'}</button>
          </form>
        </Panel>}
        {tab === 'tutorial' ? <Tutorial/>
        : tab === 'settings' ? <Settings key={projectId} project={project} token={token} fail={fail} tabOrder={tabOrder} reorderTabs={reorderTabs}
          update={(updated) => setProjects((old) => old.map((p) => p.id === updated.id ? updated : p))}
          remove={() => {
            setProjects((items) => items.filter((item) => item.id !== projectId))
            if (current.current.project === projectId) chooseProject(projects.find((item) => item.id !== projectId)?.id ?? '')
          }}/>
        : !project ? <section className="empty large"><Mark/><h1>Seu espaço de pesquisa</h1><p>Crie um projeto para organizar suas fontes e auditar a tese.</p><button className="primary" onClick={() => setNewProject(true)}><Plus size={17}/> Criar projeto</button></section>
        : tab === 'overview' ? <Overview project={project} documents={documents} runs={runs} go={navigate} openRun={openRun}/>
        : tab === 'library' ? <Library key={projectId} project={project} documents={documents} token={token} refresh={reloadDocuments} fail={fail} open={openChatSource}
          upload={pdfUploads[projectId]} importPdfs={importPdfs}
          compare={() => navigate('revisions')}/>
        : tab === 'chat' ? <Chat key={projectId} project={project} token={token} fail={fail} open={openChatSource}/>
        : tab === 'deep' ? null
        : tab === 'revisions' ? <RevisionComparison key={projectId} projectId={projectId} token={token} documents={documents} open={setSource}/>
        : <Audits key={projectId} documents={documents} runs={runs} report={report} runId={runId} token={token}
          choose={openRun} back={closeRun} refreshReport={reloadReport} refreshHistory={reload} open={openChatSource} showThesis={showThesis} fail={fail}/>}
        {project && <div className="retained-pane" hidden={tab !== 'deep'}>
          <DeepAnalysis key={projectId} visible={tab === 'deep'} project={project} articles={articleCount} token={token} refresh={reload}
            documents={documents} preview={openChatSource} open={openRun} settings={() => navigate('settings')}/>
        </div>}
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

function Overview({project, documents, runs, go, openRun}: {
  project: Project; documents: Document[]; runs: Run[]; go: (tab: Tab) => void; openRun: (id: string) => void
}) {
  const theses = documents.filter((item) => item.kind === 'thesis' && item.status === 'ready').length
  const next = documents.length ? 'deep' : 'library'
  return <>
    <div className="page-heading project-heading"><div><h1>{project.name}</h1>
      <p>Organize os artigos da pesquisa e verifique um material com a Análise profunda.</p></div>
      <button className="primary" onClick={() => go(next)}>
        {next === 'library' ? <Upload size={17}/> : <ScanText size={17}/>}
        {next === 'library' ? 'Importar documentos' : 'Nova análise profunda'}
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
const pdfStatusLabels: {state: string; label: string; singular?: string; alwaysShow?: boolean}[] = [
  {state: 'ready', label: 'processados', singular: 'processado', alwaysShow: true},
  {state: 'queued', label: 'na fila', alwaysShow: true},
  {state: 'running', label: 'em processamento', alwaysShow: true},
  {state: 'cancelling', label: 'cancelando'},
  {state: 'cancelled', label: 'cancelados', singular: 'cancelado'},
  {state: 'failed', label: 'com falha'},
  {state: 'paused', label: 'pausados', singular: 'pausado'},
]
const searchForm = (value: string) => value.toLocaleLowerCase('pt-BR').normalize('NFD')
  .replace(/\p{M}/gu, '').replace(/[^\p{L}\p{N}]+/gu, ' ').trim()

function libraryTitle(doc: Document) {
  const title = doc.metadata.title?.trim() ?? ''
  return title && !['untitled', 'sem titulo'].includes(searchForm(title)) ? title : doc.name
}

function Library({project, documents, token, refresh, fail, open, compare, upload, importPdfs}: {
  project: Project; documents: Document[]; token: string; refresh: () => Promise<void>; fail: Fail; open: (source: Source) => void
  compare: () => void; upload?: PdfUpload; importPdfs: (fields: FormData) => Promise<boolean>
}) {
  const [filter, setFilter] = useState('')
  const [kind, setKind] = useState('article')
  const [message, setMessage] = useState('')
  const [entryMode, setEntryMode] = useState<'pdf' | 'text'>('pdf')
  const [shownLanguage, setShownLanguage] = useState('')
  const [shownKind, setShownKind] = useState('')
  const [shownStatus, setShownStatus] = useState('')
  const [savingText, setSavingText] = useState(false)
  const [fileCount, setFileCount] = useState(0)
  const [editing, setEditing] = useState<string>()
  const [changingDocuments, setChangingDocuments] = useState<string[]>([])
  const searchInput = useRef<HTMLInputElement>(null)
  // The document list is the knowledge base: only reference articles. Material sent for analysis and thesis
  // versions stay out of it (thesis versions are reached through "Comparar versões").
  const library = documents.filter(isLibraryDocument)
  const pdfCounts = new Map<string, number>()
  for (const doc of documents) {
    if (doc.format === 'pdf') pdfCounts.set(doc.status, (pdfCounts.get(doc.status) ?? 0) + 1)
  }
  const pendingPdfs = activeDocumentStates.reduce((count, state) => count + (pdfCounts.get(state) ?? 0), 0)
  const uploadProgress = upload?.progress
  const busy = savingText || Boolean(uploadProgress)
  const tooManyFiles = fileCount > maxLibraryPdfs
  const query = searchForm(filter).split(' ').filter(Boolean)
  const filtersActive = Boolean(query.length || shownLanguage || shownStatus || shownKind)
  const options = library.filter((doc) =>
    (!shownKind || doc.kind === shownKind) && (!shownLanguage || (doc.metadata.language ?? 'und') === shownLanguage) && (!shownStatus || doc.status === shownStatus) &&
    [doc.name, doc.metadata.title, doc.metadata.authors, doc.metadata.doi, String(doc.metadata.year ?? '')].some((field) => {
      const normalized = searchForm(field ?? '')
      return query.every((word) => normalized.includes(word))
    }))

  async function importDocs(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || pendingPdfs || tooManyFiles) return
    const form = event.currentTarget
    if (await importPdfs(new FormData(form))) {
      form.reset()
      setFileCount(0)
    }
  }

  async function changeProcessing(document: string, action: 'cancel' | 'reprocess') {
    setChangingDocuments((current) => [...current, document])
    try {
      await json('/documents/' + document + '/' + action, token, 'POST')
      await refresh()
    } catch (reason) {
      fail(reason)
      await refresh().catch(() => undefined)
    } finally { setChangingDocuments((current) => current.filter((id) => id !== document)) }
  }

  function clearFilters() {
    setFilter(''); setShownLanguage(''); setShownStatus(''); setShownKind('')
    searchInput.current?.focus()
  }

  return <>
    <div className="page-heading"><div><h1>Biblioteca</h1></div>
      {documents.filter((item) => item.kind === 'thesis' && item.status === 'ready').length >= 2 &&
        <button className="secondary" onClick={compare}><GitCompareArrows size={17}/> Comparar versões</button>}
    </div>
    <Panel title="Adicionar documentos">
      <div className="pdf-status" role="status" aria-atomic="true">
        <strong>PDFs do projeto</strong>
        <ul>
          {pdfStatusLabels.map(({state, label, singular, alwaysShow}) => {
            const count = pdfCounts.get(state) ?? 0
            return (alwaysShow || count > 0) && <li key={state}><strong>{count}</strong> {count === 1 ? singular ?? label : label}</li>
          })}
        </ul>
      </div>
      <div className="mode-select" role="group" aria-label="Forma de importação">
        <button className="secondary" aria-pressed={entryMode === 'pdf'} disabled={busy} onClick={() => setEntryMode('pdf')}>Arquivos PDF</button>
        <button className="secondary" aria-pressed={entryMode === 'text'} disabled={busy} onClick={() => { setEntryMode('text'); setFileCount(0) }}>Colar texto da tese</button>
      </div>
      {entryMode === 'pdf' ?
        <form className="stack" onSubmit={importDocs}>
          <label>Tipo de documento<select name="kind" value={kind} disabled={busy || pendingPdfs > 0} onChange={(e) => setKind(e.target.value)}><option value="article">Artigos científicos</option>{Object.entries(libraryKinds).filter(([value]) => value !== 'article').map(([value, label]) =>
            <option value={value} key={value}>{label}</option>)}<option value="thesis">Tese</option></select></label>
          <label>{kind === 'pagina_web' ? 'Arquivos PDF ou HTML' : 'Arquivos PDF'}<input type="file" name="files"
            accept={kind === 'pagina_web' ? '.pdf,.html,.htm,application/pdf,text/html' : '.pdf,application/pdf'} multiple required
            disabled={busy || pendingPdfs > 0} aria-invalid={tooManyFiles} aria-describedby="upload-limit"
            onChange={(event) => setFileCount(event.currentTarget.files?.length ?? 0)}/></label>
          <small id="upload-limit">Até {maxLibraryPdfs} PDFs por lote.</small>
          {tooManyFiles && <p className="notice error" role="alert">Selecione até {maxLibraryPdfs} PDFs. Você selecionou {fileCount}.</p>}
          {uploadProgress ? <div className="pdf-upload-progress">
            <span role="status">Envio em andamento · {uploadProgress.checked} de {uploadProgress.total} verificados</span>
            <progress aria-label="Arquivos verificados no envio" value={uploadProgress.checked} max={uploadProgress.total}/>
          </div> : pendingPdfs > 0 && <p className="notice" role="status">
            {pendingPdfs} {pendingPdfs === 1 ? 'PDF pendente' : 'PDFs pendentes'}. Aguarde o processamento para enviar outro lote.
          </p>}
          <button className="primary" disabled={busy || pendingPdfs > 0 || tooManyFiles}>
            <Upload size={16}/>{uploadProgress ? 'Enviando…' : kind === 'pagina_web' ? 'Importar arquivos' : 'Importar PDFs'}
          </button>
        </form>
      :
        <form className="stack" onSubmit={async (e) => {
          e.preventDefault(); const form = e.currentTarget; const data = new FormData(form)
          setSavingText(true); setMessage('')
          try {
            const saved = await json<Document & {duplicate?: boolean}>('/projects/' + project.id + '/text', token, 'POST', Object.fromEntries(data))
            setMessage(saved.duplicate ? 'Este trecho já está na biblioteca.' : 'Trecho adicionado à fila.')
            form.reset(); await refresh()
          }
          catch (reason) { fail(reason) }
          finally { setSavingText(false) }
        }}>
          <label>Título<input name="name" maxLength={180} required/></label>
          <label>Texto<textarea name="text" rows={3} maxLength={300000} required/></label>
          <button className="secondary" disabled={busy}><Plus size={16}/> Adicionar à biblioteca</button>
        </form>
      }
      {entryMode === 'pdf' && upload?.error && <p className="notice error upload-message" role="alert">{upload.error}</p>}
      {entryMode === 'pdf' && upload?.message && <p className="notice upload-message" role="status">{upload.message}</p>}
      {entryMode === 'text' && message && <p className="notice upload-message" role="status">{message}</p>}
    </Panel>
    <Panel title="Base de conhecimento · artigos de referência">
      <div className="section-flow">
      <div className="library-filters" role="group" aria-label="Filtros da biblioteca">
      <input ref={searchInput} type="search" aria-label="Pesquisar por título ou nome do arquivo" placeholder="Pesquisar artigo"
        value={filter} onChange={(e) => setFilter(e.target.value)}/>
      <select aria-label="Filtrar por tipo de fonte" value={shownKind} onChange={(event) => setShownKind(event.target.value)}>
        <option value="">Todos os tipos</option>{Object.entries(libraryKinds).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
      </select>
      <select aria-label="Filtrar por idioma" value={shownLanguage} onChange={(e) => setShownLanguage(e.target.value)}>
        <option value="">Todos os idiomas</option><option value="pt">Português</option>
        <option value="en">Inglês</option><option value="und">Não identificado</option>
      </select>
      <select aria-label="Filtrar por situação do processamento" value={shownStatus} onChange={(e) => setShownStatus(e.target.value)}>
        <option value="">Todas as situações</option><option value="queued">Na fila</option>
        <option value="running">Em processamento</option><option value="ready">Concluídos</option>
        <option value="cancelling">Cancelando</option><option value="cancelled">Cancelados</option>
        <option value="failed">Falharam</option><option value="paused">Pausados</option>
      </select>
      </div>
      {filtersActive && <div className="filter-summary">
        <small role="status">{options.length} de {library.length} artigos</small>
        <button type="button" className="text-button" onClick={clearFilters}>Limpar filtros</button>
      </div>}
      {!options.length ? <div className="empty"><LibraryBig size={26}/><h3>{filtersActive ? 'Nenhum resultado' : 'Nenhum documento importado'}</h3></div>
        : <div className="list">{options.map((doc) => <div className="entry" key={doc.id}>
          <div className="entry-row"><FileText size={19}/><div className="entry-content"><strong>{libraryTitle(doc)}</strong>
            {libraryTitle(doc) !== doc.name && <small>{doc.name}</small>}
            <p>{libraryKinds[doc.kind as LibraryKind] ?? 'Material de análise'}
              {doc.metadata.language === 'pt' ? ' · Português' : doc.metadata.language === 'en' ? ' · Inglês' : ''}
              {doc.metadata.year ? ' · ' + doc.metadata.year : ''}{doc.metadata.pages ? ' · ' + doc.metadata.pages + ' pág.' : ''}</p>
            {Boolean(doc.metadata.review_pages?.length) && <p>Revisar extração nas páginas {doc.metadata.review_pages?.join(', ')}.</p>}
            {Boolean(doc.metadata.ocr_pages?.length) && <p>Texto reconhecido por {doc.metadata.ocr_engine === 'rocm' ? 'OCR AMD' : 'OCR'} nas páginas {doc.metadata.ocr_pages?.join(', ')}.</p>}
            {doc.error && <p role="status">{doc.error}</p>}</div>
            {status(doc.status)}
          </div>
          <div className="entry-actions">
            {doc.status === 'ready' && doc.format === 'pdf' && <button className="text-button" onClick={() => open({document: doc.id, page: 1, name: doc.name})}>Abrir PDF <ArrowUpRight size={14}/></button>}
            {doc.status === 'ready' && doc.format === 'html' && <button className="text-button" onClick={() => open({document: doc.id, page: 1, name: doc.name, format: doc.format})}>Abrir texto <ArrowUpRight size={14}/></button>}
            {doc.status === 'ready' && <button className="text-button" onClick={() => setEditing(editing === doc.id ? undefined : doc.id)}>Editar metadados</button>}
            {doc.format === 'pdf' && (doc.status === 'queued' || doc.status === 'running') && <button className="text-button" type="button"
              aria-label={`Cancelar processamento de ${doc.name}`} disabled={changingDocuments.includes(doc.id)}
              onClick={() => void changeProcessing(doc.id, 'cancel')}>Cancelar</button>}
            {(doc.status === 'failed' || doc.status === 'cancelled') && <button className="secondary" type="button"
              disabled={changingDocuments.includes(doc.id)} onClick={() => void changeProcessing(doc.id, 'reprocess')}>Reprocessar</button>}
          </div>
          {doc.status === 'ready' && doc.kind === 'article' && doc.metadata.doi &&
            <DoiCheck key={doc.metadata.doi} documentId={doc.id} doi={doc.metadata.doi} token={token}/>}
          {editing === doc.id && <form className="stack metadata" onSubmit={async (e) => {
            e.preventDefault(); const values = new FormData(e.currentTarget)
            try {
              await json('/documents/' + doc.id + '/metadata', token, 'PATCH', {
                title: values.get('title'), authors: values.get('authors'), year: Number(values.get('year')) || null, doi: values.get('doi') || null, url: values.get('url') || null, own_work: values.has('own_work'),
              }); setEditing(undefined); await refresh()
            } catch (reason) { fail(reason) }
          }}>
            <label>Título<input name="title" defaultValue={doc.metadata.title || doc.name} required/></label>
            <div className="columns"><label>Autores ou instituição<input name="authors" defaultValue={doc.metadata.authors}/></label>
              <label>Ano<input name="year" type="number" min="1000" max="2200" defaultValue={doc.metadata.year}/></label></div>
            <label>DOI<input name="doi" defaultValue={doc.metadata.doi}/></label>
            <label>URL da publicação<input name="url" type="url" defaultValue={doc.metadata.url}/></label>
            <label className="toggle"><input name="own_work" type="checkbox" defaultChecked={doc.metadata.own_work}/> Trabalho próprio</label>
            <button className="secondary">Salvar metadados</button>
          </form>}
        </div>)}</div>}
      </div>
    </Panel>
  </>
}

function runMetadata(run: Run, doc?: Document) {
  const kind = run.scope.material_kind ?? doc?.kind
  return {kind, language: run.scope.language ?? doc?.metadata.language,
    section: kind === 'thesis' ? (run.scope.section?.title || run.scope.chapter) : ''}
}

function RunList({runs, documents, choose}: {runs: Run[]; documents: Document[]; choose: (id: string) => void}) {
  return <div className="list">{runs.map((run) => {
    const doc = documents.find((item) => item.id === run.document)
    const {kind, language, section} = runMetadata(run, doc)
    const typeLabel = kind === 'thesis' ? 'Tese' : kind === 'article' ? 'Artigo' : 'Outro texto'
    const languageLabel = language === 'pt' ? 'Português' : language === 'en' ? 'Inglês' : 'Idioma não identificado'
    return <button className="entry-row run-row" key={run.id} onClick={() => choose(run.id)}>
      <ScanText size={19}/><span className="entry-content"><strong>{doc?.name ?? 'Análise'}</strong>
        <span>{typeLabel} · {languageLabel}{section && ` · ${section}`} · {run.next_part}/{run.total} trechos</span></span>{status(run.status)}<ArrowRight size={16}/>
    </button>
  })}</div>
}

const scopeLabels: Record<NonNullable<Finding['scope_match']>, string> = {
  direto: 'População, medida e condições comparáveis.',
  parcial: 'A fonte cobre apenas parte do escopo da afirmação.',
  incompatível: 'A população, a medida ou as condições diferem da afirmação.',
  incerto: 'Os detalhes disponíveis não permitem confirmar a comparação.',
}

function Audits({documents, runs, report, runId, token, choose, back, refreshReport, refreshHistory, open, showThesis, fail}: {
  documents: Document[]; runs: Run[]; report?: Report; runId: string; token: string
  choose: (id: string) => void; back: () => void; refreshReport: () => Promise<void>; refreshHistory: () => Promise<void>
  open: (source: Source) => void; showThesis: (finding: ThesisLocation) => void; fail: Fail
}) {
  const [filter, setFilter] = useState<Verdict | ''>('')
  const [originFilter, setOriginFilter] = useState<CitationOrigin | ''>('')
  const [pendingOnly, setPendingOnly] = useState(false)
  const [kindFilter, setKindFilter] = useState('')
  const [languageFilter, setLanguageFilter] = useState('')
  const [sectionFilter, setSectionFilter] = useState('')
  const [retryingLocations, setRetryingLocations] = useState(false)
  const [hideTechnical, setHideTechnical] = useState(false)
  const [chapter, setChapter] = useState('')
  const [problem, setProblem] = useState('')
  const articles = documents.filter((doc) => isLibraryDocument(doc) && doc.status === 'ready')
  const chapters = Object.entries((report?.results ?? []).reduce<Record<string, number>>((counts, row) => {
    if (row.chapter) counts[row.chapter] = (counts[row.chapter] ?? 0) + 1
    return counts
  }, Object.create(null)))
  const hasTechnical = (row: Finding) => Boolean(row.extraction_detail || row.extraction_status === 'localizacao_nao_confirmada')
  const problemsFor = (row: Finding) => [
    row.citation_status === 'não localizada' ? 'Referência não encontrada' : '',
    row.citation_status === 'sem citação' ? 'Trecho sem citação' : '',
    row.verdict === 'contraditória' ? 'Contradição' : '',
  ].filter(Boolean)
  const problemCounts = Object.entries((report?.results ?? []).reduce<Record<string, number>>((counts, row) => {
    for (const name of problemsFor(row)) counts[name] = (counts[name] ?? 0) + 1
    return counts
  }, {}))
  const visibleFindings = report?.results.filter((row) => (!filter || row.verdict === filter) &&
    (!originFilter || row.citation_origin === originFilter) &&
    (!chapter || row.chapter === chapter) && (!problem || problemsFor(row).includes(problem)) &&
    (!hideTechnical || !hasTechnical(row) || row.verdict !== 'indeterminada') &&
    (!pendingOnly || (row.needs_review && !row.review))) ?? []
  const comparison = report?.scope.mode === 'analysis'
  const deep = report?.scope.mode === 'deep'
  const hasUnlocated = report?.status === 'concluida_com_pendencias' ||
    (deep && report?.status === 'completed' && report.results.some((row) => hasTechnical(row) && !row.review))

  async function retryLocations(part?: number) {
    if (retryingLocations) return
    setRetryingLocations(true)
    try {
      const run = await json<{id: string}>('/audits/' + runId + '/retry-locations' + (part === undefined ? '' : '?part=' + part), token, 'POST')
      setFilter(''); setOriginFilter(''); setPendingOnly(false); setChapter(''); setProblem(''); choose(run.id)
      await refreshHistory()
    } catch (reason) { fail(reason) }
    finally { setRetryingLocations(false) }
  }

  async function download(format: 'csv' | 'json' | 'pdf' | 'docx' | 'pdf-annotated') {
    const query = chapter ? '?chapter=' + encodeURIComponent(chapter) : ''
    const response = await request('/audits/' + runId + '/export/' + format + query, token)
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url; link.download = 'thesys-' + runId + (format === 'pdf-annotated' ? '-anotado.pdf' : '.' + format); link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  async function downloadDiagnostic() {
    const response = await request('/audits/' + runId + '/diagnostic', token)
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url; link.download = 'thesys-diagnostico-' + runId + '.md'; link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  async function vote(row: Finding, agree: boolean, source: string | undefined) {
    try {
      await json('/audits/' + runId + '/results/' + row.claim_id + '/feedback', token, 'PUT',
        {agree, source_present: source ? source === 'yes' : null})
      await refreshReport()
    } catch (reason) { fail(reason) }
  }
  if (runId && !report) return <div className="notice" role="status">Carregando auditoria…</div>
  if (report && runId) return <>
    <button className="text-button back" onClick={() => { setFilter(''); setOriginFilter(''); setPendingOnly(false); setChapter(''); setProblem(''); back() }}><ArrowLeft size={16}/> Todas as auditorias</button>
    <div className="page-heading"><div><h1>{deep ? 'Relatório de análise profunda' : comparison ? 'Relatório de análise' : 'Relatório de auditoria'}</h1>
      <p>{documents.find((doc) => doc.id === report.document)?.name}{report.scope.section && ` · ${report.scope.section.title}`} · {report.corpus_size}{' '}
        {comparison ? (report.corpus_size === 1 ? 'fonte selecionada' : 'fontes selecionadas')
          : (report.corpus_size === 1 ? 'artigo no corpus' : 'artigos no corpus')}</p></div>{status(report.status)}</div>
    {comparison || deep ? <Panel title="Cobertura da análise">
      <div className="stack">
        <p>{report.pages_processed}/{report.pages_in_scope} páginas do material processadas</p>
        {report.scope.section && <p>Páginas da seção {report.scope.section.ranges.map(({first, last}) => first === last ? first : `${first}–${last}`).join(', ')}</p>}
        {comparison && <><p>{report.scope.source_pages} páginas das fontes selecionadas · {report.next_part * (report.scope.source_batches ?? 0)}/{report.total * (report.scope.source_batches ?? 0)} comparações concluídas</p>
          <ul>{report.sources?.map((item) => <li key={item.id}>{item.name} · {item.pages} pág.</li>)}</ul></>}
        {deep && <>
          <p>{report.next_part}/{report.total} trechos processados · {report.results.length} avaliações de trechos ou afirmações</p>
          {report.metrics.total > 0 && <p>{report.metrics.verified + (report.metrics.uncited_evaluated ?? 0)} de {report.metrics.total} avaliações com evidência para classificar</p>}
        </>}
        {report.comparison && <><p><strong>Classificação geral</strong> <VerdictBadge verdict={report.comparison.verdict}/></p>
          <ConfidenceNote confidence={report.comparison.confidence}/></>}
      </div>
    </Panel> : <div className="cards">
      <div className="metric"><span>Fidelidade às fontes</span><strong>{percent(report.metrics.iff)}</strong><small>{report.metrics.iff_denominator ?? report.metrics.verified} afirmações no denominador</small></div>
      {report.metrics.hallucination_risk && <div className="metric"><span>Possível alucinação</span><strong>{report.metrics.hallucination_risk.alta + report.metrics.hallucination_risk.moderada}</strong><small>{report.metrics.hallucination_risk.alta} de risco alto · {report.metrics.hallucination_risk.moderada} moderado. Alerta de conteúdo sem lastro nas fontes, não indica a autoria</small></div>}
      {report.metrics.integrity !== undefined && <div className="metric"><span>Integridade das citações</span><strong>{percent(report.metrics.integrity)}</strong><small>Inclui fontes fora do escopo e afirmações sem referência ({report.metrics.assessed ?? 0}){report.metrics.uncited_evaluated ? `; ${report.metrics.uncited_evaluated} sem citação avaliadas na biblioteca` : ''}</small></div>}
      <div className="metric"><span>Cobertura de verificação</span><strong>{percent(report.metrics.coverage)}</strong><small>{report.metrics.verified + (report.metrics.uncited_evaluated ?? 0)} de {report.metrics.total} afirmações</small></div>
      <div className="metric"><span>Páginas processadas</span><strong>{report.pages_processed}/{report.pages_in_scope}</strong><small>{report.pending_review} pendências de revisão</small></div>
    </div>}
    <Panel title="Progresso e escopo" description={report.scope.chapter || (deep ? 'Texto extraível do material' : 'Intervalo selecionado da tese')}>
      <div className="stack progress-panel">
        <progress value={report.next_part} max={report.total || 1} aria-label="Progresso da auditoria"/>
        <p>{report.next_part} de {report.total} trechos processados{!report.scope.section && ` · Páginas ${report.scope.first} a ${Math.min(report.scope.last, documents.find((item) => item.id === report.document)?.metadata.pages ?? report.scope.last)}`}{report.model ? ' · ' + report.model : ''}</p>
        {report.progress && <p role="status">
          {auditStageLabels[report.progress.stage] ?? stateLabels[report.progress.stage] ?? report.progress.stage} · {report.progress.processed}
          {report.progress.total != null ? ` de ${report.progress.total}${report.progress.total_estimated ? ' estimadas' : ''}` : ''} afirmações
          {report.scope.profile && ` · Modo ${profiles[report.scope.profile]}`}
          {report.status === 'running' && report.progress.remaining_seconds != null && ` · ${Math.ceil(report.progress.remaining_seconds / 60)} min restantes (estimativa)`}
          {report.progress.current_pause_seconds > 0 && ` · ${Math.floor(report.progress.current_pause_seconds)} s nesta pausa`}
        </p>}
        <p aria-label="Consumo da auditoria">
          {report.usage.calls} chamadas · {report.usage.input.toLocaleString('pt-BR')} tokens de entrada · {report.usage.output.toLocaleString('pt-BR')} de saída ·
          {' '}{report.usage.cost_usd.toLocaleString('pt-BR', {style: 'currency', currency: 'USD', maximumFractionDigits: 6})} registrados
          {report.usage.unconfirmed_calls > 0 && ` · ${report.usage.unconfirmed_calls} chamadas com consumo pendente`}
        </p>
        {report.error && <p className="notice" role="status">{report.error}</p>}
        {report.technical_health && <p className={report.technical_health.alert ? 'notice' : ''}>
          {percent(report.technical_health.percentage)} dos trechos tiveram falhas técnicas de extração
          {report.technical_health.alert && '. Confira os limites e teste o provedor em Configurações.'}
        </p>}
        <div className="button-row">
          {hasUnlocated && <button className="primary" disabled={retryingLocations} onClick={() => void retryLocations()}>
            {retryingLocations ? 'Preparando análise…' : report.status === 'concluida_com_pendencias' ? 'Reprocessar pendências' : 'Reprocessar trechos sem localização'}
          </button>}
          {([...activeAuditStates, 'paused', 'failed', 'cancelled']).includes(report.status) &&
            (['paused', 'aguardando_provedor', 'retry_wait'].includes(report.status) ? ['cancel', 'resume'] : [activeAuditStates.includes(report.status) ? 'cancel' : 'resume']).map((action) =>
            <button className="secondary" key={action} onClick={async () => {
              try { await json('/audits/' + runId + '/' + action, token, 'POST'); await refreshReport() } catch (reason) { fail(reason) }
            }}>{action === 'cancel' ? 'Cancelar' : 'Retomar'}</button>)}
          <button className="secondary" onClick={() => void download('csv').catch(fail)}><ArrowDownToLine size={16}/> CSV</button>
          <button className="secondary" onClick={() => void download('json').catch(fail)}><ArrowDownToLine size={16}/> JSON</button>
          <button className="secondary" onClick={() => void download('pdf').catch(fail)}><ArrowDownToLine size={16}/> PDF</button>
          {!comparison && documents.some((item) => item.id === report.document && item.format === 'pdf') &&
            report.results.some((row) => row.citation_origin) &&
            <button className="secondary" onClick={() => void download('pdf-annotated').catch(fail)}><ArrowDownToLine size={16}/> PDF anotado</button>}
          <button className="secondary" onClick={() => void download('docx').catch(fail)}><ArrowDownToLine size={16}/> DOCX</button>
          <button className="secondary" title="Resultados, falhas, chamadas ao modelo, tempos e erros do log, para enviar ao suporte"
            onClick={() => void downloadDiagnostic().catch(fail)}><ArrowDownToLine size={16}/> Relatório de diagnóstico</button>
        </div>
      </div>
    </Panel>
    {report.metrics.attribution_rate != null && <Panel title="Atribuição de fontes">
      <p>{percent(report.metrics.attribution_rate)} das afirmações classificadas por origem receberam uma atribuição.</p>
      <ul>{(Object.entries(citationOrigins) as [CitationOrigin, string][]).map(([origin, label]) =>
        <li key={origin}>{label} · {report.metrics.citation_origins?.[origin] ?? 0} afirmações
          {report.metrics.iff_by_origin?.[origin] != null && ` · Índice ${percent(report.metrics.iff_by_origin[origin])}`}</li>)}</ul>
    </Panel>}
    {report.unlocated_citations && Object.keys(report.unlocated_citations.reasons).length > 0 && <Panel title="Citações não localizadas">
      <p>{report.unlocated_citations.claims_with_source} de {report.unlocated_citations.claims_with_citation} afirmações com citação tiveram uma fonte localizada.</p>
      <ul>{Object.entries(report.unlocated_citations.reasons).map(([reason, count]) => <li key={reason}>{citationReasons[reason] ?? reason} · {count}</li>)}</ul>
      <ul>{report.unlocated_citations.frequent.map(([citation, count]) => <li key={citation}>{citation} · {count}</li>)}</ul>
    </Panel>}
    {report.bibliography_coverage && <Panel title="Cobertura da bibliografia">
      <LibraryCoverage coverage={report.bibliography_coverage.library_coverage} pending={report.bibliography_coverage.library_pending}/>
    </Panel>}
    {deep && !!report.articles?.length && <Panel title="Artigos que fundamentam a análise">
      <ul className="stack">{report.articles.map((article) => <li key={article.document}>
        <SourceLink source={{...article, name: article.title || article.name}} open={open}/>
      </li>)}</ul>
    </Panel>}
    {report.style && <StyleResults result={report.style}/>}
    {report.pilot && <Panel title="Validação com o pesquisador">
      <PilotPanel key={runId} pilot={report.pilot} audit={runId} token={token} saved={refreshReport}/>
    </Panel>}
    {report.literal_check && (!!report.literal_check.excluded?.length || !!report.literal_check.checked_parts && report.corpus_size > 0) &&
      <Panel title="Coincidências literais" description="A coincidência textual é um indício que exige avaliação humana.">
        {report.literal_check.excluded?.map((source) => <p key={source.document}>
          {source.reason === 'trabalho_proprio' ? `Coincidência com trabalho próprio em “${source.name}”, excluído da comparação.` :
            `O material coincide com “${source.name}” da biblioteca e foi excluído dessa comparação.`}
        </p>)}
        {[...new Set(report.literal_check.matches.map((item) => item.source.document))].map((document) => {
          const matches = report.literal_check!.matches.filter((item) => item.source.document === document)
          return <details open={matches.length === 1} key={document}><summary>{matches[0].source.name} · {matches.length} coincidências</summary>
            <div className="findings">{matches.map((overlap, index) =>
              <LiteralRisk key={index} overlap={overlap} open={open} showThesis={showThesis}/>)}</div>
          </details>
        })}
        {!report.literal_check.matches.length && !report.literal_check.excluded?.length && <p>Nenhuma coincidência de 15 palavras encontrada nos documentos examinados.</p>}
      </Panel>}
    <Panel title={comparison ? 'Trechos analisados' : 'Afirmações'} action={<select aria-label="Filtrar por classe" value={filter} onChange={(e) => setFilter(e.target.value as Verdict | '')}>
      <option value="">Todas as classes</option>{classes.map((value) => <option key={value}>{value}</option>)}</select>}>
      <div className="finding-controls">
      <div className="distribution">{classes.map((value) => <button data-analysis={value} aria-pressed={filter === value} key={value} onClick={() => setFilter(filter === value ? '' : value)}>
        {value} <strong>{report.metrics.counts[value] ?? 0}</strong></button>)}</div>
      {Boolean(report.metrics.indeterminate_reasons?.length) && <ul className="indeterminate-reasons" aria-label="Motivos das indeterminações">
        {report.metrics.indeterminate_reasons!.map((item) => <li key={item.code}>{item.label}: <strong>{item.count}</strong></li>)}</ul>}
      {(chapters.length > 1 || problemCounts.length > 0 || report.results.some((row) => row.citation_origin)) && <div className="button-row">
        {report.results.some((row) => row.citation_origin) &&
          <select aria-label="Filtrar por origem da fonte" value={originFilter} onChange={(event) => setOriginFilter(event.target.value as CitationOrigin | '')}>
            <option value="">Todas as origens</option>{Object.entries(citationOrigins).map(([origin, label]) =>
              <option key={origin} value={origin}>{label}</option>)}
          </select>}
        {chapters.length > 1 && <select aria-label="Filtrar por capítulo" value={chapter} onChange={(event) => setChapter(event.target.value)}>
          <option value="">Todos os capítulos</option>{chapters.map(([name, count]) => <option key={name} value={name}>{name} ({count})</option>)}
        </select>}
        {problemCounts.length > 0 && <select aria-label="Filtrar por problema" value={problem} onChange={(event) => setProblem(event.target.value)}>
          <option value="">Todos os problemas</option>{problemCounts.map(([name, count]) => <option key={name} value={name}>{name} ({count})</option>)}
        </select>}
      </div>}
      <div className="button-row">
        <label className="toggle"><input type="checkbox" checked={hideTechnical} onChange={(event) => setHideTechnical(event.target.checked)}/> Esconder pendências técnicas</label>
        <label className="toggle"><input type="checkbox" checked={pendingOnly} onChange={(event) => setPendingOnly(event.target.checked)}/> Somente pendências de revisão</label>
      </div>
      </div>
      {!visibleFindings.length && <div className="empty"><h3>{comparison ? 'Nenhum trecho neste filtro' : 'Nenhuma afirmação neste filtro'}</h3></div>}
      <div className="findings">{visibleFindings.map((row) => <div className="finding" key={row.claim_id} data-analysis={row.verdict}>
        <div className="finding-head"><VerdictBadge verdict={row.verdict}/><small>{row.assessment} · gravidade {row.severity}</small>{row.hallucination_risk && <span className={`risk-badge risk-${row.hallucination_risk}`}>Possível alucinação · risco {row.hallucination_risk}</span>}</div>
        {Boolean(row.hallucination_signals?.length) && <ul className="risk-signals" aria-label="Sinais de possível alucinação">{row.hallucination_signals!.map((item) => <li key={item.code}>{item.label}</li>)}</ul>}
        <h3>{row.extraction_status === 'trecho_original' ? 'Análise direta do trecho original' : row.claim}</h3>
        <p><strong>Justificativa</strong> {row.rationale}</p>
        {row.extraction_detail && <p><strong>Extração</strong> {row.extraction_detail}</p>}
        {hasTechnical(row) && hasUnlocated && !row.review && <button className="secondary" disabled={retryingLocations}
          onClick={() => void retryLocations(row.part)}>Reprocessar trecho</button>}
        {deep && row.scope_match && row.evidence.length > 0 && <p><strong>Escopo da evidência</strong> {scopeLabels[row.scope_match]}</p>}
        {row.citation_origin && <div>
          <p><strong>Origem da fonte</strong> {citationOrigins[row.citation_origin]}
            {(row.citation || row.citation_mention) && ` · ${row.citation || row.citation_mention}`}
            {row.citation && row.citation_status && ` · ${row.citation_status} na biblioteca`}</p>
          {row.citation_reason && <p>{row.citation_reason}
            {row.citation_location && <> <button type="button" className="text-button" onClick={() =>
              showThesis({location: {...row.citation_location!, document: row.location.document}, quote: row.citation})}>
              Ver marcador na p. {row.citation_location.page}</button></>}</p>}
        </div>}
        {!row.citation_origin && row.citation_status && <p><strong>Referência no material</strong> {row.citation_status === 'sem citação' ? 'Sem citação identificada no trecho' :
          `${row.citation} · ${row.citation_status} na biblioteca`}</p>}
        {row.readings && <details><summary>Leituras divergentes</summary>
          {row.readings.map((item, index) => <p key={index}><strong>{item.verdict}</strong> {item.rationale}</p>)}</details>}
        {row.extraction_confidence && <p><strong>Confiança da extração</strong> {row.extraction_confidence.level}
          {row.extraction_confidence.score !== null && ` · ${row.extraction_confidence.score}%`}</p>}
        {row.numeric_comparison && <div className="columns">
          <div><strong>Valor na tese {row.numeric_comparison.claimed}</strong><blockquote>{row.numeric_comparison.target}</blockquote></div>
          <div><strong>Valor na fonte {row.numeric_comparison.reported}</strong><blockquote>{row.numeric_comparison.source}</blockquote></div>
        </div>}
        {row.confidence && <ConfidenceNote confidence={row.confidence}/>}
        <button className="text-button" onClick={() => showThesis(row)}>{comparison || deep ? 'Trecho analisado' : 'Trecho da tese'} · p. {row.location.page}<ArrowUpRight size={14}/></button>
        {deep && row.quote && <details className="original-excerpt">
          <summary>Ver texto original analisado</summary>
          <blockquote>{row.quote}</blockquote>
        </details>}
        {row.evidence.map((evidence, i) => <div className="citation" key={i}><blockquote>{evidence.quote}</blockquote>
          <SourceLink source={evidence} open={open}/>
          {evidence.rerank_score !== undefined && <small>Score de relevância na busca {evidence.rerank_score.toLocaleString('pt-BR')}</small>}
        </div>)}
        {row.review?.evidence && <div className="citation">
          <strong>Evidência da revisão humana</strong>
          <blockquote>{row.review.evidence.quote}</blockquote><SourceLink source={row.review.evidence} open={open}/>
        </div>}
        {row.recommendation && <p><strong>Orientação</strong> {row.recommendation}</p>}
        {row.official_url && <a href={row.official_url} target="_blank" rel="noreferrer">Abrir publicação oficial</a>}
        {row.citation_diagnostics?.map((item) => <p key={item.citation}>{item.citation} · {citationReasons[item.reason] ?? item.reason}</p>)}
        {row.alternative_support && <div className="support"><strong>Sustentação alternativa · {row.alternative_support.verdict}</strong>
          <p>{row.alternative_support.citation_reason}</p>{row.alternative_support.evidence.map((source, index) =>
            <div key={index}><blockquote>{source.quote}</blockquote><SourceLink source={source} open={open}/></div>)}</div>}
        {row.complementary_pending && <ComplementarySources audit={runId} claim={row.claim_id} token={token} open={open}/>}
        {row.issue_types.length > 0 && <p><strong>Ocorrências</strong> {row.issue_types.join(', ')}</p>}
        {!!row.numbers_to_review?.length && <p><strong>Números a conferir</strong> {row.numbers_to_review.join(', ')}</p>}
        {row.complementary.length > 0 && <div className="support"><strong>Leituras complementares</strong>{row.complementary.map((item) => <SourceLink key={item.document} source={item} open={open}/>)}</div>}
        {report.status === 'completed' && <form className="verdict-feedback" onSubmit={(event) => {
          event.preventDefault()
          const form = event.currentTarget
          const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null
          if (button?.value !== 'agree' && button?.value !== 'disagree') return
          void vote(row, button.value === 'agree', String(new FormData(form).get('source') ?? ''))
        }}>
          <label>Fonte verificada na biblioteca<select name="source" defaultValue={
            row.feedback?.source_present === true ? 'yes' : row.feedback?.source_present === false ? 'no' : ''}>
            <option value="">Não avaliada</option><option value="yes">Presente</option><option value="no">Ausente</option>
          </select></label>
          <div className="button-row">
            <button className="secondary" value="agree" aria-pressed={row.feedback?.agree === true}>Concordo</button>
            <button className="secondary" value="disagree" aria-pressed={row.feedback?.agree === false}>Discordo</button>
          </div>
        </form>}
        <details className="details-card"><summary>{row.review ? <>Revisado · <VerdictBadge verdict={row.review.verdict}/></> : 'Registrar revisão humana'}</summary>
          <form className="stack" onSubmit={async (event) => {
            event.preventDefault(); const data = new FormData(event.currentTarget)
            const document = data.get('document')
            const page = data.get('page')
            const quote = data.get('quote')
            const evidence = (document || page || quote) ? {document, page: Number(page), quote} : null
            try {
              await json('/audits/' + runId + '/results/' + row.claim_id + '/review', token, 'PUT',
                {verdict: data.get('verdict'), note: data.get('note'), evidence, false_positive: data.has('false_positive')})
              await refreshReport()
            }
            catch (reason) { fail(reason) }
          }}>
            <label>Classificação<select name="verdict" defaultValue={row.review?.verdict ?? row.verdict}>{classes.map((value) =>
              <option key={value}>{value}</option>)}</select></label>
            <label>Nota de revisão<textarea name="note" required maxLength={1000} defaultValue={row.review?.note}/></label>
            <label className="toggle"><input type="checkbox" name="false_positive" defaultChecked={row.review?.false_positive}/> Marcar o alerta como falso positivo</label>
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
  const history = runs.map((run) => ({run, ...runMetadata(run, documents.find((doc) => doc.id === run.document))}))
  const sections = [...new Set(history.flatMap((item) => item.section ? [item.section] : []))].sort((a, b) => a.localeCompare(b, 'pt-BR'))
  const visibleRuns = history.filter(({kind, language, section}) => (!kindFilter || kindFilter === kind) &&
    (!languageFilter || languageFilter === language) && (!sectionFilter || (kind === 'thesis' && sectionFilter === section))).map(({run}) => run)
  return <>
    <div className="page-heading"><div><h1>Auditorias</h1><p>Consulte o histórico das análises deste projeto.</p></div></div>
    <Panel title="Histórico de análises" action={<div className="library-filters">
      <select aria-label="Filtrar por tipo de material" value={kindFilter} onChange={(event) => {
        setKindFilter(event.target.value)
        if (event.target.value !== 'thesis') setSectionFilter('')
      }}>
        <option value="">Todos os materiais</option><option value="thesis">Teses</option><option value="article">Artigos</option>
      </select>
      <select aria-label="Filtrar por idioma" value={languageFilter} onChange={(event) => setLanguageFilter(event.target.value)}>
        <option value="">Todos os idiomas</option><option value="pt">Português</option><option value="en">Inglês</option>
      </select>
      {kindFilter === 'thesis' && <select aria-label="Filtrar por seção da tese" value={sectionFilter} onChange={(event) => setSectionFilter(event.target.value)}>
        <option value="">Todas as seções</option>{sections.map((section) => <option key={section} value={section}>{section}</option>)}
      </select>}
    </div>}>
      {visibleRuns.length ? <RunList runs={visibleRuns} documents={documents} choose={choose}/>
        : <div className="empty"><h3>{runs.length ? 'Nenhuma análise corresponde aos filtros' : 'Nenhuma análise registrada'}</h3></div>}
    </Panel>
  </>
}

function ChatTurns({items, open}: {items: Conversation[]; open: (source: Source) => void}) {
  return items.map((item, i) => <div className="turn" key={i}>
    <div className="question">{item.question}</div>
    <AssistantMessage><div className="answer" data-analysis={item.response.analysis?.verdict}>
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
    </div></AssistantMessage>
  </div>)
}

function AssistantMessage({children}: {children: ReactNode}) {
  return <div className="assistant-message"><Mark/><div><span className="sr-only">Thesys</span>{children}</div></div>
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

const chatProgressMessages = [
  'Buscando evidências…',
  'Cavando informações...',
  'Checando o que temos por aqui...',
  'Validando a resposta...',
  'Ajudando o (a) pesquisador (a)...',
  'Tentando resolver esse quebra-cabeça...',
  'Conferindo resultados...',
]

function ChatProgress() {
  const [step, setStep] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => setStep((current) => (current + 1) % chatProgressMessages.length), 4000)
    return () => window.clearInterval(timer)
  }, [])
  return <p className="chat-status" role="status">{chatProgressMessages[step]}</p>
}

function Chat({project, token, fail, open}: {
  project: Project; token: string; fail: Fail; open: (source: Source) => void
}) {
  const [items, setItems] = useState<Conversation[]>([])
  const [session, setSession] = useState('')
  const [view, setView] = useState<'current' | 'archive'>('current')
  const [question, setQuestion] = useState('')
  const [action, setAction] = useState<ChatAction>('')
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [loadingHistory, setLoadingHistory] = useState(true)
  const [historyError, setHistoryError] = useState('')
  const [historyAttempt, setHistoryAttempt] = useState(0)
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
  const canSend = Boolean(session && question.trim()) && !busy && !loadingHistory && !archiving && !importing && !pendingSources
  const path = '/projects/' + project.id + '/chat'
  useEffect(() => () => { answerRequest.current?.abort() }, [])
  const readConversation = useCallback(async () => {
    const response = await request(path, token)
    return {session: response.headers.get(chatSessionHeader) ?? '', items: await response.json() as Conversation[]}
  }, [path, token])
  useEffect(() => { let active = true; void readConversation().then((conversation) => {
    if (!conversation.session) throw new Error('A sessão da conversa não foi recebida.')
    if (active) { setItems(conversation.items); setSession(conversation.session); setHistoryError('') }
  }).catch((reason) => {
    if (active) setHistoryError(reason instanceof Error ? reason.message : 'Não foi possível abrir a conversa.')
  }).finally(() => {
    if (active) setLoadingHistory(false)
  }); return () => { active = false } }, [readConversation, historyAttempt])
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
      setItems([]); setSources([]); setQuestion(''); setAction(''); setSourceText(''); setPasteNotice(''); setShowSources(false)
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
      const response = await ask(path, token, sent, session, action, () => {
        void readSources().then(setSources).catch(() => undefined)
      }, controller.signal)
      setItems((old) => [...old, {question: sent, response}])
      setAction('')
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
        : historyError ? <div className="chat-empty">
          <p role="alert">{historyError}</p>
          <button type="button" className="secondary" onClick={() => {
            setLoadingHistory(true); setHistoryAttempt((attempt) => attempt + 1)
          }}>Tentar carregar a conversa</button>
        </div>
        : !items.length && !busy && <div className="chat-empty">
          <Mark/><h2>Como posso ajudar?</h2><p>Faça perguntas, peça sugestões ou trabalhe em um texto.</p>
        </div>}
      <div className="messages" role="log" aria-label="Mensagens">
        <ChatTurns items={items} open={open}/>
        {busy && <div className="turn"><div className="question">{pendingQuestion}</div>
          <AssistantMessage><ChatProgress/></AssistantMessage></div>}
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
            }} aria-expanded={showSources} aria-controls={showSources ? 'chat-sources' : undefined}><Paperclip size={16}/> Fontes</button>
            {showSources && <ChatSources key={session} project={project.id} path={path} token={token} session={session} sources={sources}
              text={sourceText} setText={setSourceText} disabled={!session || archiving} busy={importing} setBusy={setImporting}
              close={() => { setShowSources(false); sourceButton.current?.focus() }}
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
        <div className="composer-hint">
          <select aria-label="Recurso do chat" value={action} disabled={busy || archiving}
            onChange={(event) => setAction(event.target.value as ChatAction)}>
            <option value="">Pergunta livre</option>
            <optgroup label="Ferramentas locais">
              <option value="passages">Buscar trechos</option>
              <option value="references">Listar referências</option>
            </optgroup>
            <optgroup label="Habilidades com IA">
              <option value="synthesis">Sintetizar evidências</option>
              <option value="compare">Comparar fontes</option>
            </optgroup>
          </select>
          <small><span>Enter para enviar · Shift+Enter para nova linha</span>
            <span>{question.length.toLocaleString('pt-BR')}/{chatTextLimit.toLocaleString('pt-BR')}</span></small>
        </div>
      </div>
    </footer>
    </>}
  </section>
}

const themes = [
  {id: 'light', label: 'Claro', icon: Sun},
  {id: 'dark', label: 'Escuro', icon: Moon},
  {id: 'system', label: 'Sistema', icon: Monitor},
] as const
type Theme = typeof themes[number]['id']

function Appearance() {
  const [theme, setTheme] = useState<Theme>(() => themes.find(({id}) => id === document.documentElement.dataset.theme)?.id ?? 'system')

  function chooseTheme(value: Theme) {
    if (value === 'system') delete document.documentElement.dataset.theme
    else document.documentElement.dataset.theme = value
    setTheme(value)
    try { localStorage.setItem('thesys-theme', value) }
    catch { /* The selection stays active for the current page. */ }
  }

  return <Panel title="Aparência">
    <fieldset className="theme-options">
      <legend>Tema</legend>
      <div className="theme-choices">{themes.map(({id, label, icon: Icon}) => <label key={id}>
        <input type="radio" name="theme" value={id} checked={theme === id} onChange={() => chooseTheme(id)}/>
        <Icon size={18} aria-hidden="true"/><span>{label}</span>
      </label>)}</div>
    </fieldset>
  </Panel>
}

function ShortcutOrder({order, reorder}: {order: PrimaryTab[]; reorder: (order: PrimaryTab[]) => void}) {
  const [dragged, setDragged] = useState<PrimaryTab>()
  const [dropTarget, setDropTarget] = useState<PrimaryTab>()
  const [announcement, setAnnouncement] = useState('')

  function move(key: PrimaryTab, destination: number) {
    const index = order.indexOf(key)
    if (destination < 0 || destination >= order.length || destination === index) return
    const changed = [...order]
    changed.splice(index, 1)
    changed.splice(destination, 0, key)
    reorder(changed)
    setAnnouncement(`${primaryTabByKey[key].label}, posição ${destination + 1} de ${order.length}.`)
  }

  return <Panel title="Atalhos da barra lateral" description="Arraste pelo puxador ou use as setas para reorganizar.">
    <ol className="shortcut-order">{order.map((key, index) => {
      const {label, icon: Icon} = primaryTabByKey[key]
      return <li key={key} data-drop={dropTarget === key && dragged !== key}
        onDragOver={(event) => {
          if (!dragged) return
          event.preventDefault()
          event.dataTransfer.dropEffect = 'move'
          setDropTarget(key)
        }}
        onDrop={(event) => {
          if (!dragged) return
          event.preventDefault()
          move(dragged, index)
          setDragged(undefined)
          setDropTarget(undefined)
        }}>
        <span className="shortcut-handle" data-drag-handle draggable aria-hidden="true"
          onDragStart={(event) => {
            event.dataTransfer.setData('text/plain', key)
            event.dataTransfer.effectAllowed = 'move'
            setDragged(key)
          }}
          onDragEnd={() => { setDragged(undefined); setDropTarget(undefined) }}><GripVertical size={17}/></span>
        <span className="shortcut-label"><Icon size={18} aria-hidden="true"/>{label}</span>
        <button type="button" className="icon" aria-label={`Subir ${label}`} disabled={index === 0}
          onClick={() => move(key, index - 1)}><ArrowUp size={17}/></button>
        <button type="button" className="icon" aria-label={`Descer ${label}`} disabled={index === order.length - 1}
          onClick={() => move(key, index + 1)}><ArrowDown size={17}/></button>
      </li>
    })}</ol>
    <span role="status" className="sr-only">{announcement}</span>
    <button type="button" className="text-button" disabled={order.every((key, index) => key === defaultTabOrder[index])}
      onClick={() => { reorder(defaultTabOrder); setAnnouncement('Ordem padrão restaurada.') }}>Restaurar ordem padrão</button>
  </Panel>
}

function InstitutionAliases({path, token, fail}: {path: string; token: string; fail: Fail}) {
  const [aliases, setAliases] = useState('')
  const [saved, setSaved] = useState('')
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let active = true
    setLoading(true)
    json<{aliases: Record<string, string[]>}>(path, token).then(({aliases}) => {
      if (active) setAliases(Object.entries(aliases).map(([key, names]) => [key.toUpperCase(), ...names].join(' | ')).join('\n'))
    }).catch((error) => { if (active) fail(error) }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [path, token, fail])
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setLoading(true); setSaved('')
    try {
      const entries = aliases.split(/\n/).filter((line) => line.trim()).map((line) => {
        const [key, ...names] = line.split('|').map((item) => item.trim())
        return [key, names]
      })
      await json(path, token, 'PUT', {aliases: Object.fromEntries(entries)})
      setSaved('Nomes institucionais salvos.')
    } catch (error) { fail(error) }
    finally { setLoading(false) }
  }
  return <Panel title="Autorias institucionais">
    <form className="stack" onSubmit={save}>
      <label>Nomes adicionais neste projeto<textarea rows={4} value={aliases} disabled={loading} onChange={(event) => { setAliases(event.target.value); setSaved('') }}
        placeholder="IBGE | Instituto Brasileiro de Geografia e Estatística"/></label>
      <small>Digite uma sigla por linha e separe os nomes da instituição com barras verticais.</small>
      <button className="secondary" disabled={loading}>Salvar nomes institucionais</button>
      {saved && <p role="status">{saved}</p>}
    </form>
  </Panel>
}

function Settings({project, token, fail, update, remove, tabOrder, reorderTabs}: {
  project?: Project; token: string; fail: Fail; update: (project: Project) => void; remove: () => void
  tabOrder: PrimaryTab[]; reorderTabs: (order: PrimaryTab[]) => void
}) {
  const [confirm, setConfirm] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deletionError, setDeletionError] = useState('')
  const [provider, setProvider] = useState<ProviderStatus>()
  const [checkingProvider, setCheckingProvider] = useState(false)
  const projectPath = project ? '/projects/' + project.id : ''
  useEffect(() => {
    let active = true
    setProvider(undefined)
    if (projectPath) void json<ProviderStatus>(projectPath + '/llm', token)
      .then((data) => { if (active) setProvider(data) }).catch((reason) => { if (active) fail(reason) })
    return () => { active = false }
  }, [projectPath, token, fail])

  async function runProviderCheck() {
    if (!projectPath || checkingProvider) return
    setCheckingProvider(true)
    try { setProvider(await json(projectPath + '/llm/check', token, 'POST')) }
    catch (reason) { fail(reason) }
    finally { setCheckingProvider(false) }
  }

  async function deleteProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (deleting || !project) return
    const form = event.currentTarget
    const confirmation = String(new FormData(form).get('confirmation') ?? '').trim()
    if (!confirmation) return
    form.reset()
    setDeletionError('')
    setDeleting(true)
    try {
      await request('/projects/' + project.id, token, {method: 'DELETE', headers: {'X-Thesys-Confirm-Token': confirmation}})
      remove()
    } catch (reason) {
      setDeletionError(reason instanceof Error ? reason.message : 'Não foi possível excluir o projeto.')
    } finally { setDeleting(false) }
  }

  return <>
    <div className="page-heading"><h1>Configurações</h1></div>
    <Appearance/>
    <ShortcutOrder order={tabOrder} reorder={reorderTabs}/>
    {project && <><Panel title="Envio à API de linguagem" description="Trechos podem ser enviados ao provedor configurado pelo administrador.">
      <label className="toggle"><input type="checkbox" checked={Boolean(project.consent)} onChange={async (event) => {
        try { update(await json('/projects/' + project.id, token, 'PATCH', {consent: event.target.checked})) }
        catch (reason) { fail(reason) }
      }}/> Autorizo o envio dos trechos necessários para chat e auditoria.</label>
    </Panel>
    <Panel title="Provedor do modelo">
      {provider && <div className="stack">
        <p>{provider.configured ? provider.model : 'O servidor ainda precisa de URL, modelo e chave.'}</p>
        {provider.extraction_model && provider.extraction_model !== provider.model && <p>Extração com {provider.extraction_model}</p>}
        {provider.reasoning && <p>Modelo de raciocínio. Os tokens de raciocínio também contam no limite de saída.</p>}
        {(provider.output_profile?.claims || provider.output_profile?.deep_analysis) && <details><summary>Volume de saída observado</summary>
          {provider.output_profile.claims && <p>Extração · p95 de {provider.output_profile.claims.p95} tokens em {provider.output_profile.claims.sample} chamadas</p>}
          {provider.output_profile.deep_analysis && <p>Análise profunda · p95 de {provider.output_profile.deep_analysis.p95} tokens em {provider.output_profile.deep_analysis.sample} chamadas</p>}
        </details>}
        {provider.detail && <p className={provider.status === 'failed' ? 'notice error' : 'notice'} role="status">{provider.detail}</p>}
        <button type="button" className="secondary" disabled={checkingProvider || !provider.configured}
          onClick={() => void runProviderCheck()}>{checkingProvider ? 'Testando conexão…' : 'Testar conexão'}</button>
      </div>}
    </Panel>
    <InstitutionAliases key={project.id} path={projectPath + '/institution-aliases'} token={token} fail={fail}/>
    <Panel title="Excluir projeto" description="A exclusão remove documentos, dados derivados, conversas e auditorias do armazenamento ativo.">
      {confirm ? <form className="stack" onSubmit={(event) => void deleteProject(event)}>
        <p>Para excluir <strong>{project.name}</strong> definitivamente, digite o mesmo token usado para entrar.</p>
        <label>Token de acesso<input type="password" name="confirmation" autoComplete="off" required autoFocus disabled={deleting}/></label>
        {deletionError && <p className="notice error" role="alert">{deletionError}</p>}
        <div className="button-row"><button className="danger" disabled={deleting}>{deleting ? 'Excluindo…' : 'Confirmar exclusão'}</button>
          <button type="button" className="secondary" disabled={deleting} onClick={() => { setConfirm(false); setDeletionError('') }}>Cancelar</button></div>
      </form> : <button className="danger" onClick={() => setConfirm(true)}>Excluir projeto</button>}
    </Panel></>}
  </>
}

createRoot(document.getElementById('root')!).render(<App/>)

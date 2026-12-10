import { lazy, Suspense, useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import {
  ArrowDownToLine, ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, ChevronDown, CircleHelp, FileText,
  FolderOpen, LibraryBig, LockKeyhole, LogOut, MessageSquare, Plus, ScanText, Send, Settings2, Upload, X,
} from 'lucide-react'
import {
  ask, classes, json, request, type Conversation, type Document, type Finding, type Project, type Report,
  type Run, type Source, type Verdict,
} from './client'
import './style.css'

const PdfViewer = lazy(() => import('./PdfViewer'))
const stateLabels: Record<string, string> = {
  queued: 'Na fila', running: 'Em andamento', ready: 'Disponível', completed: 'Concluída',
  cancelled: 'Cancelada', paused: 'Pausada', failed: 'Falhou',
}
const tabs = [
  {key: 'overview', label: 'Visão geral', icon: FolderOpen},
  {key: 'library', label: 'Biblioteca', icon: LibraryBig},
  {key: 'audit', label: 'Auditorias', icon: ScanText},
  {key: 'chat', label: 'Chat', icon: MessageSquare},
  {key: 'settings', label: 'Configurações', icon: Settings2},
] as const
type Tab = typeof tabs[number]['key']

function Mark() { return <div className="mark"><BookOpen size={22} strokeWidth={1.8}/></div> }
function percent(value: number | null | undefined) {
  return value == null ? '—' : value.toLocaleString('pt-BR', {maximumFractionDigits: 1}) + '%'
}
function status(value: string) {
  return <span className={'status status-' + value}><i/>{stateLabels[value] ?? value}</span>
}
function SourceLink({source, open}: {source: Source; open: (source: Source) => void}) {
  return <button className="source" onClick={() => open(source)}><FileText size={15}/><span>{source.name} · p. {source.page}</span><ArrowUpRight size={14}/></button>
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
  const project = projects.find((item) => item.id === projectId)
  const [documentSource, setDocumentSource] = useState<{name: string; text: string; page: number}>()

  const fail = useCallback((failure: unknown) => {
    setError(failure instanceof Error ? failure.message : 'Não foi possível concluir a operação.')
  }, [])

  const reload = useCallback(async () => {
    if (!projectId || !token) return
    const [docs, audits] = await Promise.all([
      json<Document[]>('/projects/' + projectId + '/documents', token),
      json<Run[]>('/projects/' + projectId + '/audits', token),
    ])
    setDocuments(docs)
    setRuns(audits)
  }, [projectId, token])

  const reloadReport = useCallback(async () => {
    if (runId && token) setReport(await json<Report>('/audits/' + runId + '/results', token))
  }, [runId, token])

  useEffect(() => {
    if (!token) return
    let active = true
    json<Project[]>('/projects', token).then((items) => {
      if (!active) return
      setProjects(items)
      setProjectId((id) => items.some((p) => p.id === id) ? id : items[0]?.id ?? '')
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
    const refresh = () => { if (active) void reload().catch(fail) }
    refresh()
    const interval = window.setInterval(refresh, 3300)
    return () => { active = false; window.clearInterval(interval) }
  }, [reload, projectId, token, fail])

  useEffect(() => {
    if (!runId) return
    void reloadReport().catch(fail)
    const interval = window.setInterval(() => { void reloadReport().catch(fail) }, 3800)
    return () => window.clearInterval(interval)
  }, [runId, reloadReport, fail])

  function chooseProject(id: string) {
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

  function openRun(id: string) {
    setRunId(id); setReport(undefined); setTab('audit')
  }

  async function showThesis(finding: Finding) {
    const doc = documents.find((item) => item.id === finding.location.document)
    if (doc?.format === 'pdf') {
      setSource({name: doc.name, document: doc.id, page: finding.location.page, quote: finding.quote})
      return
    }
    try {
      const page = await json<{text: string}>('/documents/' + finding.location.document + '/pages/' + finding.location.page, token)
      setDocumentSource({name: doc?.name ?? 'Tese', text: page.text, page: finding.location.page})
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

  const active = tabs.find((item) => item.key === tab)!
  return <div className="workspace">
    <aside className="sidebar">
      <div className="brand"><Mark/><div><strong>Thesys</strong><span>Orientador acadêmico</span></div></div>
      <div className="project-select">
        <label htmlFor="project">Projeto</label>
        <div className="select-wrap"><select id="project" value={projectId} onChange={(event) => chooseProject(event.target.value)}>
          {!project && <option value="">Selecione um projeto</option>}
          {projects.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
        </select><ChevronDown size={16}/></div>
        <button className="new-project" onClick={() => setNewProject(true)}><Plus size={16}/> Novo projeto</button>
      </div>
      <nav aria-label="Área de trabalho">{tabs.map(({key, label, icon: Icon}) =>
        <button key={key} className={key === tab ? 'nav-active' : ''} aria-current={key === tab ? 'page' : undefined}
          onClick={() => { setTab(key); setError('') }}><Icon size={19}/><span>{label}</span></button>)}</nav>
      <div className="sidebar-bottom"><span><LockKeyhole size={15}/> Biblioteca local</span>
        <button onClick={() => { sessionStorage.removeItem('thesys-token'); setToken(''); chooseProject(''); setProjects([]) }}><LogOut size={17}/> Sair</button>
      </div>
    </aside>
    <main className="main">
      <header className="top"><span><active.icon size={16}/> {active.label}</span>{project && <span className="top-project">{project.name}</span>}</header>
      <div className="content">
        {error && <div className="notice error" role="alert">{error}<button className="icon" onClick={() => setError('')} aria-label="Fechar aviso"><X size={16}/></button></div>}
        {newProject && <Panel title="Novo projeto" action={<button className="icon" onClick={() => setNewProject(false)} aria-label="Fechar"><X size={18}/></button>}>
          <form className="inline-form" onSubmit={makeProject}><label>Nome do projeto<input name="name" maxLength={100} required autoFocus/></label><button className="primary">Criar projeto</button></form>
        </Panel>}
        {!project ? <section className="empty large"><Mark/><h1>Seu espaço de pesquisa</h1><p>Crie um projeto para organizar suas fontes e auditar a tese.</p><button className="primary" onClick={() => setNewProject(true)}><Plus size={17}/> Criar projeto</button></section>
        : tab === 'overview' ? <Overview project={project} documents={documents} runs={runs} go={setTab} openRun={openRun}/>
        : tab === 'library' ? <Library key={projectId} project={project} documents={documents} token={token} refresh={reload} fail={fail} open={setSource}/>
        : tab === 'chat' ? <Chat key={projectId} project={project} token={token} fail={fail} open={setSource}/>
        : tab === 'settings' ? <Settings project={project} token={token} fail={fail} update={(updated) => setProjects((old) => old.map((p) => p.id === updated.id ? updated : p))}
          remove={() => { const remaining = projects.filter((item) => item.id !== projectId); setProjects(remaining); chooseProject(remaining[0]?.id ?? '') }}/>
        : <Audits project={project} documents={documents} runs={runs} report={report} runId={runId} token={token}
          choose={openRun} back={() => { setRunId(''); setReport(undefined) }} refresh={reload} refreshReport={reloadReport}
          open={setSource} showThesis={showThesis} fail={fail}/>}
      </div>
    </main>
    {source && <Suspense fallback={<div className="loading-toast" role="status">Abrindo evidência…</div>}>
      <PdfViewer source={source} token={token} close={() => setSource(undefined)}/></Suspense>}
    {documentSource && <dialog ref={(element) => { if (element && !element.open) element.showModal() }} onCancel={() => setDocumentSource(undefined)} aria-label="Trecho da tese">
      <div className="dialog-header"><div><h2>{documentSource.name}</h2><p>Página {documentSource.page}</p></div>
      <button className="icon" aria-label="Fechar" onClick={() => setDocumentSource(undefined)}><X size={20}/></button></div>
      <pre className="text-preview">{documentSource.text}</pre>
    </dialog>}
  </div>
}

function Overview({project, documents, runs, go, openRun}: {
  project: Project; documents: Document[]; runs: Run[]; go: (tab: Tab) => void; openRun: (id: string) => void
}) {
  return <>
    <div className="page-heading"><div><h1>{project.name}</h1><p>Acompanhe suas fontes, auditorias e revisões em um só lugar.</p></div>
      <button className="primary" onClick={() => go('library')}><Upload size={17}/> Importar documentos</button></div>
    <div className="cards">
      <div className="metric"><LibraryBig size={21}/><span>Artigos disponíveis</span><strong>{documents.filter((d) => d.kind === 'article' && d.status === 'ready').length}</strong></div>
      <div className="metric"><FileText size={21}/><span>Teses disponíveis</span><strong>{documents.filter((d) => d.kind === 'thesis' && d.status === 'ready').length}</strong></div>
      <div className="metric"><ScanText size={21}/><span>Auditorias concluídas</span><strong>{runs.filter((run) => run.status === 'completed').length}</strong></div>
    </div>
    <Panel title="Auditorias recentes" action={<button className="secondary" onClick={() => go('audit')}>Abrir auditorias <ArrowRight size={15}/></button>}>
      {runs.length ? <RunList runs={runs.slice(0, 5)} documents={documents} choose={openRun}/> : <div className="empty"><ScanText size={30}/><h3>Nenhuma auditoria iniciada</h3><p>Importe sua tese e os artigos que deseja conferir.</p></div>}
    </Panel>
    <div className="notice"><CircleHelp size={19}/> Use os resultados para revisão assistida e confira as citações no documento original.</div>
  </>
}

type Fail = (reason: unknown) => void
function Library({project, documents, token, refresh, fail, open}: {
  project: Project; documents: Document[]; token: string; refresh: () => Promise<void>; fail: Fail; open: (source: Source) => void
}) {
  const [filter, setFilter] = useState('')
  const [kind, setKind] = useState('article')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState<string>()
  const options = documents.filter((doc) => [doc.name, doc.metadata.title, doc.metadata.authors, doc.metadata.doi, doc.metadata.year]
    .join(' ').toLocaleLowerCase().includes(filter.toLocaleLowerCase()))

  async function importDocs(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    setBusy(true); setMessage('')
    try {
      const response = await request('/projects/' + project.id + '/documents', token, {method: 'POST', body: data})
      const result = await response.json() as {documents: {name: string; error?: string; duplicate?: boolean}[]}
      setMessage(result.documents.map((doc) => doc.name + ' · ' + (doc.error ?? (doc.duplicate ? 'Duplicado' : 'Adicionado à fila'))).join('\n'))
      form.reset()
      await refresh()
    } catch (reason) { fail(reason) }
    finally { setBusy(false) }
  }

  return <>
    <div className="page-heading"><div><h1>Biblioteca</h1><p>Importe os artigos e as versões da tese do projeto.</p></div></div>
    <div className="columns">
      <Panel title="Importar PDFs" description="Até 10 arquivos por lote.">
        <form className="stack" onSubmit={importDocs}>
          <label>Tipo de documento<select name="kind" value={kind} onChange={(e) => setKind(e.target.value)}><option value="article">Artigos científicos</option><option value="thesis">Tese</option></select></label>
          <label>Arquivos PDF<input type="file" name="files" accept=".pdf,application/pdf" multiple required/></label>
          <button className="primary" disabled={busy}><Upload size={16}/>{busy ? 'Enviando…' : 'Importar PDFs'}</button>
        </form>
        {message && <p className="notice upload-message" role="status">{message}</p>}
      </Panel>
      <Panel title="Colar trecho da tese" description="Adicione um capítulo, parágrafo ou versão em texto.">
        <form className="stack" onSubmit={async (e) => {
          e.preventDefault(); const form = e.currentTarget; const data = new FormData(form)
          try { await json('/projects/' + project.id + '/text', token, 'POST', Object.fromEntries(data)); form.reset(); await refresh() }
          catch (reason) { fail(reason) }
        }}>
          <label>Título<input name="name" maxLength={180} required/></label>
          <label>Texto<textarea name="text" rows={3} maxLength={300000} required/></label>
          <button className="secondary"><Plus size={16}/> Adicionar à biblioteca</button>
        </form>
      </Panel>
    </div>
    <Panel title="Documentos" action={<input aria-label="Pesquisar documentos" placeholder="Pesquisar documentos" value={filter} onChange={(e) => setFilter(e.target.value)}/>}>
      {!options.length ? <div className="empty"><LibraryBig size={26}/><h3>{filter ? 'Nenhum resultado' : 'Nenhum documento importado'}</h3></div>
        : <div className="list">{options.map((doc) => <div className="entry" key={doc.id}>
          <div className="entry-row"><FileText size={19}/><div className="entry-content"><strong>{doc.metadata.title || doc.name}</strong>
            <p>{doc.kind === 'article' ? 'Artigo' : 'Tese'}{doc.metadata.year ? ' · ' + doc.metadata.year : ''}{doc.metadata.pages ? ' · ' + doc.metadata.pages + ' pág.' : ''}</p>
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

function Audits({project, documents, runs, report, runId, token, choose, back, refresh, refreshReport, open, showThesis, fail}: {
  project: Project; documents: Document[]; runs: Run[]; report?: Report; runId: string; token: string
  choose: (id: string) => void; back: () => void; refresh: () => Promise<void>; refreshReport: () => Promise<void>
  open: (source: Source) => void; showThesis: (finding: Finding) => void; fail: Fail
}) {
  const [filter, setFilter] = useState<Verdict | ''>('')
  const [busy, setBusy] = useState(false)
  const theses = documents.filter((doc) => doc.kind === 'thesis' && doc.status === 'ready')
  async function download(format: 'csv' | 'json') {
    const response = await request('/audits/' + runId + '/export/' + format, token)
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url; link.download = 'thesys-' + runId + '.' + format; link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  if (runId && !report) return <div className="notice" role="status">Carregando auditoria…</div>
  if (report && runId) return <>
    <button className="text-button back" onClick={() => { setFilter(''); back() }}><ArrowLeft size={16}/> Todas as auditorias</button>
    <div className="page-heading"><div><h1>Relatório de auditoria</h1><p>{documents.find((doc) => doc.id === report.document)?.name} · {report.corpus_size} artigos no corpus</p></div>{status(report.status)}</div>
    <div className="cards">
      <div className="metric"><span>Fidelidade às fontes</span><strong>{percent(report.metrics.iff)}</strong><small>{report.metrics.verified} afirmações no denominador</small></div>
      <div className="metric"><span>Cobertura de verificação</span><strong>{percent(report.metrics.coverage)}</strong><small>{report.metrics.verified} de {report.metrics.total} afirmações</small></div>
      <div className="metric"><span>Páginas processadas</span><strong>{report.pages_processed}/{report.pages_in_scope}</strong><small>{report.pending_review} pendências de revisão</small></div>
    </div>
    <Panel title="Progresso e escopo" description={report.scope.chapter || 'Intervalo selecionado da tese'}>
      <div className="stack progress-panel">
        <progress value={report.next_part} max={report.total || 1} aria-label="Progresso da auditoria"/>
        <p>{report.next_part} de {report.total} trechos processados · Páginas {report.scope.first} a {Math.min(report.scope.last, documents.find((item) => item.id === report.document)?.metadata.pages ?? report.scope.last)}{report.model ? ' · ' + report.model : ''}</p>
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
    <Panel title="Afirmações" action={<select aria-label="Filtrar por classe" value={filter} onChange={(e) => setFilter(e.target.value as Verdict | '')}>
      <option value="">Todas as classes</option>{classes.map((value) => <option key={value}>{value}</option>)}</select>}>
      <div className="distribution">{classes.map((value) => <button className={filter === value ? 'selected' : ''} key={value} onClick={() => setFilter(filter === value ? '' : value)}>
        {value} <strong>{report.metrics.counts[value]}</strong></button>)}</div>
      {!report.results.some((row) => !filter || filter === row.verdict) && <div className="empty"><h3>Nenhuma afirmação neste filtro</h3></div>}
      <div className="findings">{report.results.filter((row) => !filter || row.verdict === filter).map((row) => <div className="finding" key={row.claim_id}>
        <div className="finding-head"><span className="verdict">{row.verdict}</span><small>{row.assessment} · gravidade {row.severity}</small></div>
        <h3>{row.claim}</h3><p>{row.rationale}</p>
        <button className="text-button" onClick={() => showThesis(row)}>Trecho da tese · p. {row.location.page}<ArrowUpRight size={14}/></button>
        {row.evidence.map((evidence, i) => <div className="citation" key={i}><blockquote>{evidence.quote}</blockquote><SourceLink source={evidence} open={open}/></div>)}
        <p><strong>Orientação</strong> {row.recommendation}</p>
        {row.issue_types.length > 0 && <p><strong>Ocorrências</strong> {row.issue_types.join(', ')}</p>}
        {!!row.numbers_to_review?.length && <p><strong>Números a conferir</strong> {row.numbers_to_review.join(', ')}</p>}
        {row.complementary.length > 0 && <div className="support"><strong>Leituras complementares</strong>{row.complementary.map((item) => <SourceLink key={item.document} source={item} open={open}/>)}</div>}
        <details><summary>{row.review ? 'Revisado · ' + row.review.verdict : 'Registrar revisão humana'}</summary>
          <form className="stack" onSubmit={async (event) => {
            event.preventDefault(); const data = new FormData(event.currentTarget)
            try { await json('/audits/' + runId + '/results/' + row.claim_id + '/review', token, 'PUT', Object.fromEntries(data)); await refreshReport() }
            catch (reason) { fail(reason) }
          }}>
            <label>Classificação<select name="verdict" defaultValue={row.review?.verdict ?? row.verdict}>{classes.map((value) => <option key={value} disabled={!row.evidence.length && value !== 'indeterminada'}>{value}</option>)}</select></label>
            <label>Nota de revisão<textarea name="note" required maxLength={1000} defaultValue={row.review?.note}/></label>
            <button className="secondary">Salvar revisão</button>
          </form>
        </details>
      </div>)}</div>
    </Panel>
  </>
  return <>
    <div className="page-heading"><div><h1>Auditorias</h1><p>Compare as afirmações da tese com as fontes citadas.</p></div></div>
    <Panel title="Nova auditoria" description="Selecione a tese e o escopo que deseja verificar.">
      {!project.consent && <p className="notice">Ative o envio de trechos nas configurações do projeto para habilitar auditorias.</p>}
      {!theses.length && <p className="notice">Importe uma tese e aguarde a extração na biblioteca.</p>}
      <form className="stack" onSubmit={async (e) => {
        e.preventDefault()
        const values = new FormData(e.currentTarget)
        const body = Object.fromEntries([...values].filter(([, value]) => value !== '').map(([key, value]) =>
          [key, ['first', 'last', 'paragraph_first', 'paragraph_last'].includes(key) ? Number(value) : value]))
        setBusy(true)
        try { const run = await json<Run>('/projects/' + project.id + '/audits', token, 'POST', body); choose(run.id); await refresh() }
        catch (reason) { fail(reason) } finally { setBusy(false) }
      }}>
        <label>Tese<select name="document" required defaultValue=""><option value="" disabled>Selecione uma tese</option>{theses.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <div className="columns"><label>Página inicial<input type="number" name="first" min={1} max={1500} placeholder="1"/></label>
          <label>Página final<input type="number" name="last" min={1} max={1500} placeholder="Última página"/></label></div>
        <label>Capítulo<input name="chapter" maxLength={120} placeholder="Opcional. Informe o título na tese."/></label>
        <div className="columns"><label>Parágrafo inicial<input type="number" name="paragraph_first" min={1} placeholder="1"/></label>
          <label>Parágrafo final<input type="number" name="paragraph_last" min={1} placeholder="Último parágrafo"/></label></div>
        <label>Referências adicionais<textarea name="bibliography" rows={2} placeholder="Cole a bibliografia quando ela não estiver no documento."/></label>
        <label>Contexto<textarea name="context" rows={2} maxLength={800} placeholder="Descreva o trecho quando as referências estiverem ausentes."/></label>
        <button className="primary" disabled={busy || !project.consent || !theses.length}><ScanText size={17}/> Iniciar auditoria</button>
      </form>
    </Panel>
    <Panel title="Histórico de auditorias">{runs.length ? <RunList runs={runs} documents={documents} choose={choose}/> : <div className="empty"><h3>Nenhuma auditoria iniciada</h3></div>}</Panel>
  </>
}

function Chat({project, token, fail, open}: {project: Project; token: string; fail: Fail; open: (source: Source) => void}) {
  const [items, setItems] = useState<Conversation[]>([])
  const [question, setQuestion] = useState('')
  const [language, setLanguage] = useState('português')
  const [busy, setBusy] = useState(false)
  const path = '/projects/' + project.id + '/chat'
  useEffect(() => { let active = true; void json<Conversation[]>(path, token).then((history) => {
    if (active) setItems(history)
  }).catch(fail); return () => { active = false } }, [path, token, fail])
  return <>
    <div className="page-heading"><div><h1>Chat</h1><p>Consulte sua biblioteca e abra a fonte original das evidências.</p></div></div>
    <Panel title="Conversa">
      {!items.length && <div className="empty"><MessageSquare size={30}/><h3>O que você quer verificar?</h3><p>Inclua o autor, ano ou DOI quando souber a referência.</p></div>}
      <div className="messages" aria-live="polite">{items.map((item, i) => <div className="turn" key={i}>
        <div className="question">{item.question}</div><div className="answer"><p>{item.response.text}</p>
          {item.response.evidence.map((evidence, i) => <div className="citation" key={i}><blockquote>{evidence.quote}</blockquote><SourceLink source={evidence} open={open}/></div>)}</div></div>)}
      {busy && <p role="status">Buscando evidências…</p>}</div>
      <form className="stack composer" onSubmit={async (event) => {
        event.preventDefault(); if (!question.trim()) return; setBusy(true)
        try { const answer = await ask(path, token, question.trim(), language); setItems((old) => [...old, {question: question.trim(), response: answer}]); setQuestion('') }
        catch (reason) { fail(reason) } finally { setBusy(false) }
      }}>
        <label>Pergunta<textarea value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={2000} placeholder="Ex. Quais limitações o artigo relata?" rows={3} required/></label>
        <div className="composer-actions"><label>Idioma da resposta<input value={language} onChange={(e) => setLanguage(e.target.value)} minLength={2} maxLength={40} required/></label>
          <button className="primary" disabled={busy}><Send size={16}/> Enviar</button></div>
      </form>
    </Panel>
  </>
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

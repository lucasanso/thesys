import type {StyleResult} from './StyleAnalysis'

export const classes = ['sustentada', 'parcial', 'contraditória', 'não sustentada', 'fora do escopo da fonte', 'fonte não disponível', 'sem atribuição', 'indeterminada'] as const
export type Verdict = typeof classes[number] | 'sem referência'
export const citationOrigins = {
  explicita: 'Citação explícita',
  herdada: 'Citação herdada',
  mencao_autoral: 'Menção autoral',
  inferida_rag: 'Fonte inferida pela busca',
  sem_atribuicao: 'Sem atribuição',
} as const
export type CitationOrigin = keyof typeof citationOrigins
export type Project = {id: string; name: string; consent: number}
export type Source = {document: string; name: string; page: number; quote?: string; section?: string; printed?: string;
  format?: 'pdf' | 'txt' | 'docx' | 'html'; start?: number; end?: number; rerank_score?: number}
export type Confidence = {score: number | null; level: string; factors: string[]; method: string}
export type LiteralOverlap = {excerpt: string; words: number; start: number; end: number; quoted: boolean; source: Source;
  type?: string; risk?: boolean; coverage?: number;
  location?: {document: string; page: number; start: number; end: number}}
export const libraryKinds = {
  article: 'Artigo científico', relatorio_institucional: 'Relatório institucional',
  documento_oficial: 'Documento oficial', pagina_web: 'Página web', livro: 'Livro',
} as const
export type LibraryKind = keyof typeof libraryKinds
export function isLibraryDocument(document: Document) { return Object.hasOwn(libraryKinds, document.kind) }
export const profiles = {rapido: 'Rápido', padrao: 'Padrão', rigoroso: 'Rigoroso'} as const
export type Document = {
  id: string; name: string; kind: LibraryKind | 'thesis' | 'chat' | 'analysis'; format: 'pdf' | 'txt' | 'docx' | 'html'; status: string; error?: string
  metadata: {url?: string; own_work?: boolean; title?: string; authors?: string; year?: number; doi?: string; pages?: number; review_pages?: number[]; ocr_pages?: number[]; ocr_engine?: 'rocm' | 'tesseract'; language?: 'pt' | 'en' | 'und' }
}
export type PageRange = {first: number; last: number}
export type ThesisSection = {id: string; title: string; ranges: PageRange[]}
export type Run = {
  id: string; status: string; scope: {first: number; last: number; chapter: string; paragraph_first: number; paragraph_last: number;
    mode?: 'analysis' | 'deep'; profile?: keyof typeof profiles; source_pages?: number; source_batches?: number;
    material_kind?: 'thesis' | 'article' | 'other'; language?: 'pt' | 'en' | 'und'; section?: ThesisSection}
  progress?: {stage: string; processed: number; total: number | null; total_estimated: boolean;
    remaining_seconds: number | null; paused_seconds: number; current_pause_seconds: number}
  document: string; next_part: number; total: number; error?: string; created: string; model: string; corpus_size: number
}
export type Finding = {
  claim_id: string; claim: string; quote: string; verdict: Verdict; rationale: string;
  location: {page: number; document: string; start?: number; end?: number}
  issue_types: string[]; recommendation: string; evidence: Source[]; citation: string; complementary: Source[]
  complementary_pending?: boolean; official_url?: string; processing_status?: string;
  citation_diagnostics?: {citation: string; reason: string}[];
  alternative_support?: {verdict: Verdict; evidence: Source[]; citation_reason: string};
  needs_review: boolean; severity: string; assessment: string; numbers_to_review?: string[]; citation_status?: string
  citation_origin?: CitationOrigin; citation_reason?: string; citation_mention?: string
  citation_location?: {page: number; start: number; end: number}
  hallucination_risk?: 'alta' | 'moderada' | null; hallucination_signals?: {code: string; label: string}[]
  extraction_status?: 'localizacao_nao_confirmada' | 'sem_afirmacao' | 'sem_citacao' | 'trecho_original'
  extraction_detail?: string; extraction_issue?: string; part?: number; chapter?: string
  readings?: {verdict: Verdict; rationale: string; scope_match: string}[]
  numeric_comparison?: {target: string; source: string; claimed: string; reported: string}
  extraction_confidence?: {score: number | null; level: string; factors: string[]}
  feedback?: {agree: boolean; source_present: boolean | null} | null
  scope_match?: 'direto' | 'parcial' | 'incompatível' | 'incerto'
  confidence?: Confidence
  review?: {verdict: Verdict; note: string; evidence?: Source | null; false_positive?: boolean}; missing_information: string[]
}
export type BibliographyAvailability = {library_coverage: {available: number; ambiguous: number; unavailable: number};
  library_pending: {entry: string; status: 'ambiguous' | 'unavailable'}[]}
export type Report = Run & {
  bibliography_coverage?: BibliographyAvailability
  metrics: {iff: number | null; coverage: number | null; integrity?: number | null; assessed?: number; uncited_evaluated?: number; hallucination_risk?: {alta: number; moderada: number}; counts: Record<Verdict, number>; verified: number; total: number;
    iff_denominator?: number; citation_origins?: Partial<Record<CitationOrigin, number>>;
    iff_by_origin?: Partial<Record<CitationOrigin, number | null>>; attribution_rate?: number | null;
    indeterminate_reasons?: {code: string; label: string; count: number}[]}
  pages_processed: number; pages_in_scope: number; pending_review: number; results: Finding[]
  usage: {input: number; output: number; cost_usd: number; calls: number; unconfirmed_calls: number; reserved_usd?: number; failed_calls?: number}
  literal_check?: {checked_parts: number; matches: LiteralOverlap[]; excluded?: {document: string; name: string; reason: string}[]}
  unlocated_citations?: {reasons: Record<string, number>; frequent: [string, number][]; claims_with_citation: number; claims_with_source: number}
  comparison?: {verdict: Verdict; confidence: Confidence}
  sources?: {id: string; name: string; pages: number}[]
  articles?: (Source & {title?: string; doi?: string})[]
  style?: StyleResult
  technical_health?: {affected_parts: number; percentage: number; alert: boolean; issues: Record<string, number>}
  pilot?: Pilot
}
export type CitationCheck = {counts: {located: number; ambiguous: number; missing: number}; truncated: boolean; coverage_percent?: number | null;
  pending: {citation: string; pages: number[]; status: 'ambiguous' | 'missing'; reason?: string; candidates: {id: string; name: string}[]}[];
  bibliography?: Partial<BibliographyAvailability> & {entries: number; missing_count: number; unused_count: number; dois: string[]; unused: string[];
    missing: {citation: string; pages: number[]}[]; mismatches: {citation: string; reason: string; suggestion: string}[]} | null}
export type Estimate = {parts: number; sample: number; seconds: number | null; cost_usd: number | null; citation_check?: CitationCheck}
export type Pilot = {conclusive_reviewed: number; sample: number; ece_sample: number; completed: boolean;
  metrics: Record<string, {value: number | boolean | null; target: number | boolean; direction: 'max' | 'min'; passed: boolean | null}>;
  record: {manual_seconds: number; tool_seconds: number; citations_present: number; citations_correct: number;
    budget_usd: number; rating: number; reuse: boolean} | null}
export type ProviderStatus = {configured: boolean; model?: string; extraction_model?: string; reasoning?: boolean; mode?: string;
  status: 'untested' | 'ok' | 'failed'; detail?: string; checked_at?: string;
  output_profile?: Record<string, {sample: number; p95: number}>}
export type Answer = {text: string; evidence: Source[];
  documents?: Source[];
  analysis?: {verdict: Verdict; confidence: Confidence; literal_overlap?: LiteralOverlap | null}}
export type Conversation = {question: string; response: Answer}
export type ChatAction = '' | 'passages' | 'references' | 'synthesis' | 'compare'
export type ArchivedConversation = {id: string; title: string | null; archived_at: string; expires_at: string}
export type ArchiveDetails = ArchivedConversation & {messages: Conversation[]; sources: Document[]}
export const chatSessionHeader = 'X-Thesys-Chat-Session'
export const maxLibraryPdfs = 200

export function credentials(token: string) {
  return {Authorization: 'Bearer ' + token}
}

function apiDetail(data: unknown) {
  if (!data || typeof data !== 'object' || !('detail' in data) || ('title' in data && 'type' in data)) return ''
  if (typeof data.detail === 'string') return data.detail.trim()
  if (!Array.isArray(data.detail)) return ''
  return data.detail.flatMap((item: unknown) => {
    if (!item || typeof item !== 'object' || !('msg' in item) || typeof item.msg !== 'string') return []
    return [item.msg.replace(/^Value error, /, '')]
  }).join(' ')
}

function httpError(status: number) {
  if (status === 401 || status === 403) {
    return `O servidor bloqueou o acesso (HTTP ${status}). Se estiver no Codex, reabra a prévia e tente novamente.`
  }
  if (status >= 500) return `O serviço do Thesys retornou um erro (HTTP ${status}). Tente novamente em instantes.`
  return `Não foi possível concluir a operação (HTTP ${status}).`
}

class HttpFailure extends Error {
  constructor(public readonly status: number, message: string) { super(message) }
}

export async function request(path: string, token: string, init?: RequestInit) {
  const headers = new Headers(init?.headers)
  headers.set('Authorization', credentials(token).Authorization)
  if (typeof init?.body === 'string') headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch('/api' + path, {...init, headers})
  } catch (error) {
    if (!(error instanceof TypeError)) throw error
    throw new Error('Não foi possível conectar ao Thesys. Verifique sua conexão e tente novamente.', {cause: error})
  }
  if (!response.ok) {
    const detail = apiDetail(await response.json().catch(() => null))
    throw new HttpFailure(response.status, detail || httpError(response.status))
  }
  if (response.headers.get('content-type')?.toLowerCase().startsWith('text/html')) {
    throw new Error('O servidor devolveu uma página no lugar dos dados do Thesys. Se estiver no Codex, reabra a prévia.')
  }
  return response
}

export async function json<T>(path: string, token: string, method?: string, body?: object) {
  const response = await request(path, token, {method, body: body && JSON.stringify(body)})
  if (response.status === 204) return undefined as T
  return response.json().catch((error) => {
    throw new Error('O Thesys recebeu uma resposta em formato inesperado. Tente novamente.', {cause: error})
  }) as Promise<T>
}

export async function waitForDocument(project: string, token: string, id: string, signal: AbortSignal) {
  const deadline = Date.now() + 600_000
  while (true) {
    const response = await request('/projects/' + project + '/documents', token, {signal})
    const documents = await response.json() as Document[]
    const item = documents.find((document) => document.id === id)
    if (item?.status === 'ready') return item
    if (item?.status === 'cancelled') throw new Error('O processamento do PDF foi cancelado na Biblioteca.')
    if (!item || item.status === 'failed' || item.status === 'paused') {
      throw new Error(item?.error || 'A extração do material foi interrompida.')
    }
    if (Date.now() > deadline) throw new Error('O texto continua na fila de extração. Tente novamente em instantes.')
    await new Promise<void>((resolve) => window.setTimeout(resolve, 1200))
  }
}

function transientFailure(error: unknown) {
  return (error instanceof HttpFailure && [502, 503, 504].includes(error.status)) ||
    (error instanceof Error && error.cause instanceof TypeError)
}

export type UploadResult = {id?: string; name: string; error?: string; duplicate?: boolean}

export async function uploadFiles(project: string, path: string, token: string, fields: FormData,
  progress?: (checked: number, total: number, results: readonly UploadResult[]) => void, headers?: HeadersInit) {
  const files = fields.getAll('files').filter((file): file is File => file instanceof File)
  if (!files.length) throw new Error('Selecione pelo menos um arquivo.')
  const batchPath = '/projects/' + project + '/upload-batches'
  const results: UploadResult[] = []
  const send = async (group: File[], batch?: string): Promise<void> => {
    const body = new FormData()
    fields.forEach((value, key) => { if (key !== 'files') body.append(key, value) })
    group.forEach((file) => body.append('files', file))
    const partHeaders = new Headers(headers)
    if (batch) {
      partHeaders.set('X-Thesys-Upload-Batch', batch)
      partHeaders.set('Idempotency-Key', crypto.randomUUID())
    }
    const submit = () => request(path, token, {method: 'POST', headers: partHeaders, body})
    try {
      const response = await submit().catch((reason) => {
        if (batch && transientFailure(reason)) return submit()
        throw reason
      })
      const received = await response.json() as {documents: UploadResult[]}
      results.push(...received.documents)
    } catch (reason) {
      if (!(reason instanceof HttpFailure && reason.status === 413)) throw reason
      if (group.length === 1) {
        results.push({name: group[0].name, error: 'O arquivo excede o limite de tamanho do servidor.'})
      } else {
        const half = Math.ceil(group.length / 2)
        await send(group.slice(0, half), batch)
        await send(group.slice(half), batch)
        return
      }
    }
    progress?.(results.length, files.length, results)
  }
  if (files.length <= 1) {
    await send(files)
    return results
  }

  // Keep a single project batch while sending smaller HTTP requests through the gateway.
  const limit = 20 * 1024 * 1024
  const {id} = await json<{id: string}>(batchPath, token, 'POST', {files: files.length})
  try {
    let group: File[] = []
    let size = 0
    for (const file of files) {
      if (group.length && size + file.size + 1024 > limit) {
        await send(group, id)
        group = []; size = 0
      }
      group.push(file)
      size += file.size + 1024
    }
    if (group.length) await send(group, id)
    return results
  } finally {
    const finish = () => request(batchPath + '/' + id, token, {method: 'DELETE'})
    await finish().catch((reason) => transientFailure(reason) ? finish().catch(() => undefined) : undefined)
  }
}

async function waitForChat(path: string, token: string, job: string, signal?: AbortSignal) {
  const deadline = Date.now() + 600_000
  let missed = 0
  while (Date.now() < deadline) {
    signal?.throwIfAborted()
    try {
      const response = await request(`${path}/jobs/${job}`, token, {signal})
      const result = await response.json() as {status: string; response?: Answer; error?: string}
      missed = 0
      if (result.status === 'completed' && result.response) return result.response
      if (result.status === 'failed' || result.status === 'paused') {
        throw new Error(result.error || 'O processamento da pergunta foi interrompido.')
      }
    } catch (error) {
      if (!transientFailure(error) || ++missed > 8) throw error
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, 1400))
  }
  throw new Error('A pergunta continua na fila ou em processamento. Consulte o histórico em instantes.')
}

export async function ask(path: string, token: string, question: string, session: string, action: ChatAction,
  accepted: () => void, signal?: AbortSignal) {
  const requestKey = Array.from(crypto.getRandomValues(new Uint32Array(4)), (value) => value.toString(16)).join('-')
  const headers = new Headers({Accept: 'application/json', Prefer: 'respond-async', 'Idempotency-Key': requestKey})
  if (session) headers.set(chatSessionHeader, session)
  const submit = () => request(path, token, {method: 'POST', headers, body: JSON.stringify({question, action: action || undefined}), signal})
  const response = await submit().catch((error) => {
    if (!transientFailure(error) || signal?.aborted) throw error
    return submit()
  })
  if (response.status === 202) {
    const {job} = await response.json() as {job: string}
    accepted()
    return waitForChat(path, token, job, signal)
  }
  const content = await response.text().catch((error) => {
    throw new Error('A conexão foi interrompida enquanto o chat recebia a resposta.', {cause: error})
  })
  let data: unknown
  try {
    if (response.headers.get('content-type')?.startsWith('text/event-stream')) {
      // Read the original response format when the frontend is newer than the API.
      const events = content.split(/\r\n|\n|\r/).filter((line) => line.startsWith('data:'))
      data = events.map((line) => JSON.parse(line.slice(5))).find((event) => event?.type === 'answer')
    } else {
      data = JSON.parse(content)
    }
  } catch (error) {
    throw new Error('O chat recebeu uma resposta incompleta ou em formato inesperado.', {cause: error})
  }
  if (!data || typeof data !== 'object' || !('text' in data) || typeof data.text !== 'string' ||
    !('evidence' in data) || !Array.isArray(data.evidence)) {
    throw new Error('O chat recebeu uma resposta incompleta ou em formato inesperado.')
  }
  accepted()
  return data as Answer
}

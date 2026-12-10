export const classes = ['sustentada', 'parcial', 'contraditória', 'não sustentada', 'indeterminada'] as const
export type Verdict = typeof classes[number]
export type Project = {id: string; name: string; consent: number}
export type Source = {document: string; name: string; page: number; quote?: string; section?: string; printed?: string}
export type Document = {
  id: string; name: string; kind: 'article' | 'thesis'; format: 'pdf' | 'txt'; status: string; error?: string
  metadata: { title?: string; authors?: string; year?: number; doi?: string; pages?: number; review_pages?: number[] }
}
export type Run = {
  id: string; status: string; scope: {first: number; last: number; chapter: string; paragraph_first: number; paragraph_last: number}
  document: string; next_part: number; total: number; error?: string; created: string; model: string; corpus_size: number
}
export type AuditPreview = {
  parts: number; pages: number; review_pages: number[]; corpus_size: number; has_references: boolean; model: string
  citation_check: {
    counts: {located: number; missing: number; ambiguous: number}; truncated: boolean
    pending: {citation: string; pages: number[]; status: 'missing' | 'ambiguous'}[]
  }
}
export type Finding = {
  claim_id: string; claim: string; quote: string; verdict: Verdict; rationale: string; location: {page: number; document: string}
  issue_types: string[]; recommendation: string; evidence: Source[]; citation: string; complementary: Source[]
  needs_review: boolean; severity: string; assessment: string; numbers_to_review?: string[]
  review?: {verdict: Verdict; note: string; evidence?: Source | null}; missing_information: string[]
}
export type Report = Run & {
  metrics: {iff: number | null; coverage: number | null; counts: Record<Verdict, number>; verified: number; total: number}
  pages_processed: number; pages_in_scope: number; pending_review: number; results: Finding[]
  usage: {input: number; output: number; cost_usd: number; calls: number; unconfirmed_calls: number}
}
export type Answer = {text: string; evidence: Source[]}
export type Conversation = {question: string; response: Answer}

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
    throw new Error(detail || httpError(response.status))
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

export async function ask(path: string, token: string, question: string, language: string) {
  const response = await request(path, token, {method: 'POST', body: JSON.stringify({question, language})})
  const reader = response.body?.pipeThrough(new TextDecoderStream()).getReader()
  if (!reader) throw new Error('A resposta do chat não está disponível.')
  let buffer = ''
  while (true) {
    const event = await reader.read()
    buffer += event.value ?? ''
    const messages = buffer.split('\n\n')
    buffer = messages.pop() ?? ''
    for (const message of messages) {
      if (!message.startsWith('data: ')) continue
      const data = JSON.parse(message.slice(6))
      if (data.type === 'answer') {
        await reader.cancel()
        return {text: data.text, evidence: data.evidence} as Answer
      }
    }
    if (event.done) throw new Error('A transmissão terminou antes da resposta.')
  }
}

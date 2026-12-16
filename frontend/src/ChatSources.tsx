import {useState, type FormEvent} from 'react'
import {FileText, Upload, X} from 'lucide-react'
import {chatSessionHeader, request, uploadFiles, type Document, type Source, type UploadResult} from './client'

export const chatTextLimit = 3000
export const chatMaterialLimit = 30000

export function ChatSourceList({sources, open, remove, disabled}: {
  sources: Document[]; open: (source: Source) => void; remove?: (document: string) => void; disabled?: boolean
}) {
  const labels: Record<string, string> = {queued: 'Na fila', running: 'Indexando', ready: 'Disponível', failed: 'Falhou', paused: 'Pausada'}
  return <ul className="chat-source-list">{sources.map((source) => <li key={source.id}>
    {source.status === 'ready'
      ? <button className="source" type="button" onClick={() => open({document: source.id, name: source.name, page: 1, format: source.format})}>
          <FileText size={15}/><span>{source.name}</span>
        </button>
      : <span>{source.name}</span>}
    <small>{source.size_bytes != null && `${(source.size_bytes / 1024).toLocaleString('pt-BR', {maximumFractionDigits: 1})} KB · `}
      {labels[source.status] ?? source.status}</small>
    {remove && <button type="button" className="icon" disabled={disabled} aria-label={`Remover ${source.name}`}
      onClick={() => remove(source.id)}><X size={15}/></button>}
  </li>)}</ul>
}

export function ChatSources({project, path, token, session, sources, text, setText, disabled, busy, setBusy, changed, open, close}: {
  project: string; path: string; token: string; session: string; sources: Document[]; text: string; setText: (text: string) => void;
  disabled: boolean; busy: boolean; setBusy: (busy: boolean) => void; changed: (close: boolean) => Promise<void>; open: (source: Source) => void; close: () => void
}) {
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')

  async function submit(event: FormEvent<HTMLFormElement>, mode: 'files' | 'text') {
    event.preventDefault()
    if (busy || disabled) return
    const form = event.currentTarget
    const headers = {[chatSessionHeader]: session}
    setBusy(true)
    setError('')
    setFeedback('')
    try {
      const files = mode === 'files'
        ? await uploadFiles(project, `${path}/sources/files`, token, new FormData(form),
            (sent, total) => setFeedback(`${sent}/${total} arquivos enviados.`), headers)
        : [await (await request(`${path}/sources/text`, token, {method: 'POST', headers,
            body: JSON.stringify({name: 'Texto colado', text})})).json() as UploadResult]
      const accepted = files.filter((file) => !file.error && !file.duplicate).length
      const duplicates = files.filter((file) => file.duplicate).length
      const errors = files.filter((file) => file.error).map((file) => `${file.name} · ${file.error}`)
      setFeedback([`${accepted} na fila · ${duplicates} já cadastrados`, ...errors].join('\n'))
      const complete = errors.length === 0 && accepted + duplicates > 0
      if (complete && mode === 'text') setText('')
      if (complete && mode === 'files') form.reset()
      await changed(complete)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Não foi possível importar a fonte.')
    } finally {
      setBusy(false)
    }
  }

  async function remove(document: string) {
    if (disabled || busy) return
    setBusy(true)
    setError('')
    try {
      await request(`${path}/sources/${document}`, token, {method: 'DELETE', headers: {[chatSessionHeader]: session}})
      await changed(false)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Não foi possível remover o material.')
    } finally {
      setBusy(false)
    }
  }

  return <section className="chat-sources" id="chat-sources" aria-label="Material para análise">
    <div className="panel-head">
      <h2>Material para análise</h2>
      <button type="button" className="icon" aria-label="Fechar material para análise" onClick={close}><X size={17}/></button>
    </div>
    <p>Cole ou anexe o texto sobre o qual quer perguntar. As respostas usam a sua Biblioteca como base.</p>
    <form className="chat-source-import" onSubmit={(event) => void submit(event, 'files')}>
      <label>Arquivos PDF ou DOCX<input name="files" type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" multiple required disabled={disabled || busy}/></label>
      <button className="secondary" disabled={disabled || busy}><Upload size={15}/> Importar arquivos</button>
    </form>
    <form className="chat-source-import" onSubmit={(event) => void submit(event, 'text')}>
      <label>Texto para análise<textarea value={text} onChange={(event) => { setText(event.target.value); setError('') }}
        maxLength={chatMaterialLimit} rows={2} placeholder="Cole um trecho sobre o qual quer perguntar" disabled={disabled || busy}
        onPaste={(event) => {
          const {selectionEnd, selectionStart} = event.currentTarget
          const pasted = event.clipboardData.getData('text/plain')
          if (text.length - (selectionEnd - selectionStart) + pasted.length <= chatMaterialLimit) return
          event.preventDefault()
          setError('O material ultrapassa 30.000 caracteres. Divida o trecho antes de adicionar.')
        }}/></label>
      <button className="secondary" disabled={disabled || busy || !text.trim()}>Adicionar texto</button>
    </form>
    {error && <p className="notice error" role="alert">{error}</p>}
    {feedback && <p className="chat-source-feedback" role="status">{feedback}</p>}
    {sources.length > 0 && <ChatSourceList sources={sources} open={open} remove={(id) => void remove(id)} disabled={disabled || busy}/>}
  </section>
}

import { useState, type FormEvent } from 'react'
import { ArrowDownToLine, ArrowUpRight, GitCompareArrows } from 'lucide-react'
import { json, type Document, type Source } from './client'

type VersionRange = {document: string; first: number; last: number | null}
type Paragraph = {page: number; start: number; end: number; text: string}
type Segment = {type: 'equal' | 'added' | 'removed'; text: string}
type ChangeKind = 'modified' | 'added' | 'removed' | 'moved'
type Comparison = {
  counts: Record<ChangeKind | 'unchanged', number>
  changes: {kind: ChangeKind; before: Paragraph | null; after: Paragraph | null; diff?: Segment[] | null}[]
}
const labels = {
  modified: 'Alterados', added: 'Incluídos', removed: 'Excluídos', moved: 'Deslocados', unchanged: 'Iguais',
} as const
const detailLabels = {modified: 'Alterado', added: 'Incluído', removed: 'Excluído', moved: 'Deslocado'} as const
const groups = Object.keys(labels) as (keyof typeof labels)[]

function range(data: FormData, side: 'before' | 'after'): VersionRange {
  return {
    document: String(data.get(side + '-document')),
    first: Number(data.get(side + '-first') || 1),
    last: data.get(side + '-last') ? Number(data.get(side + '-last')) : null,
  }
}

function VersionFields({side, title, documents}: {side: 'before' | 'after'; title: string; documents: Document[]}) {
  return <fieldset className="version-fields stack">
    <legend>{title}</legend>
    <label>Documento<select aria-label={title} name={side + '-document'} required defaultValue="">
      <option value="" disabled>Selecione uma tese</option>
      {documents.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>
    <div className="columns">
      <label>Página inicial<input aria-label={'Página inicial da ' + title.toLocaleLowerCase('pt-BR')} name={side + '-first'} type="number" min={1} max={1500} placeholder="1"/></label>
      <label>Página final<input aria-label={'Página final da ' + title.toLocaleLowerCase('pt-BR')} name={side + '-last'} type="number" min={1} max={1500} placeholder="Até o fim"/></label>
    </div>
  </fieldset>
}

export function RevisionComparison({projectId, token, documents, open}: {
  projectId: string; token: string; documents: Document[]; open: (source: Source) => void
}) {
  const versions = documents.filter((item) => item.status === 'ready' && item.kind === 'thesis')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState<ChangeKind | ''>('')
  const [comparison, setComparison] = useState<{data: Comparison; before: VersionRange; after: VersionRange}>()

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const before = range(data, 'before')
    const after = range(data, 'after')
    if (before.document === after.document) {
      setError('Selecione dois documentos diferentes.')
      return
    }
    setBusy(true); setError(''); setComparison(undefined); setFilter('')
    try {
      const result = await json<Comparison>('/projects/' + projectId + '/compare-revisions', token, 'POST', {before, after})
      setComparison({data: result, before, after})
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'A comparação não pôde ser concluída.')
    } finally {
      setBusy(false)
    }
  }

  function exportResult() {
    const file = new Blob([JSON.stringify(comparison, null, 2)], {type: 'application/json'})
    const url = URL.createObjectURL(file)
    const link = document.createElement('a')
    link.href = url; link.download = 'thesys-comparacao.json'; link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  function located(paragraph: Paragraph | null, side: 'before' | 'after') {
    if (!comparison || !paragraph) return null
    const version = versions.find((item) => item.id === comparison[side].document)
    return version?.format === 'pdf'
      ? <button className="text-button" onClick={() => open({document: version.id, page: paragraph.page, name: version.name})}>
        {side === 'before' ? 'Original' : 'Revisada'} · p. {paragraph.page} <ArrowUpRight size={14}/>
      </button>
      : <small>{side === 'before' ? 'Original' : 'Revisada'} · p. {paragraph.page}</small>
  }

  return <>
    <div className="page-heading"><div><h1>Comparar versões</h1><p>Veja o que mudou entre dois documentos da tese.</p></div></div>
    <section className="panel">
      {versions.length < 2 ? <p className="notice">Importe duas versões da tese na Biblioteca para começar.</p> :
        <form className="stack revision-form" onSubmit={submit} onChange={() => { setComparison(undefined); setError('') }}>
          <fieldset disabled={busy} className="columns revision-inputs">
            <VersionFields side="before" title="Versão original" documents={versions}/>
            <VersionFields side="after" title="Versão revisada" documents={versions}/>
          </fieldset>
          <button className="primary" disabled={busy}><GitCompareArrows size={17}/>{busy ? 'Comparando…' : 'Comparar documentos'}</button>
        </form>}
      {error && <p className="notice error" role="alert">{error}</p>}
    </section>
    {comparison && <section className="panel" aria-label="Resultado da comparação">
      <div className="panel-head"><div><h2>Alterações encontradas</h2><p>Comparação do texto extraído por parágrafo. A paginação pode mudar entre versões.</p></div>
        <button className="secondary" onClick={exportResult}><ArrowDownToLine size={16}/> Exportar JSON</button>
      </div>
      <div className="distribution">{groups.map((kind) => <span className="comparison-count" key={kind}>
        {labels[kind]} <strong>{comparison.data.counts[kind]}</strong>
      </span>)}</div>
      {!comparison.data.changes.length ? <p className="notice" role="status">Os parágrafos são iguais no intervalo selecionado.</p> : <>
        <label className="comparison-filter">Exibir<select aria-label="Tipo de alteração" value={filter}
          onChange={(event) => setFilter(event.target.value as ChangeKind | '')}>
          <option value="">Todas as alterações</option>
          {groups.filter((kind) => kind !== 'unchanged').map((kind) => <option value={kind} key={kind}>{labels[kind]}</option>)}
        </select></label>
        {filter && comparison.data.counts[filter] === 0 && <p className="notice">Nenhum parágrafo neste filtro.</p>}
        <div className="findings">{comparison.data.changes.filter((item) => !filter || item.kind === filter).map((item, index) =>
          <article className="finding" key={index}>
            <div className="finding-head"><span className="verdict">{detailLabels[item.kind]}</span>
              {located(item.before, 'before')}{located(item.after, 'after')}</div>
            {item.diff ? <p className="comparison-text">{item.diff.map((segment, i) =>
              segment.type === 'removed' ? <del key={i}>{segment.text}</del> :
              segment.type === 'added' ? <ins key={i}>{segment.text}</ins> : <span key={i}>{segment.text}</span>
            )}</p> : item.kind === 'modified'
              ? <div className="columns"><div><small>Original</small><p className="comparison-text">{item.before?.text}</p></div>
                <div><small>Revisada</small><p className="comparison-text">{item.after?.text}</p></div></div>
              : <p className="comparison-text">{(item.after ?? item.before)?.text}</p>}
          </article>)}</div>
      </>}
    </section>}
  </>
}

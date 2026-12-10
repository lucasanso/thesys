import { useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, X } from 'lucide-react'
import { GlobalWorkerOptions, Util, getDocument, type PDFDocumentProxy } from 'pdfjs-dist'
import worker from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { credentials, type Source } from './client'

GlobalWorkerOptions.workerSrc = worker

export default function PdfViewer({source, token, close}: {source: Source; token: string; close: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [page, setPage] = useState(source.page)
  const [pdf, setPdf] = useState<PDFDocumentProxy>()
  const [error, setError] = useState('')
  const [ready, setReady] = useState(false)
  const [highlight, setHighlight] = useState<{left: string; top: string; width: string; height: string}>()

  useEffect(() => { dialog.current?.showModal() }, [])
  useEffect(() => {
    const task = getDocument({
      url: '/api/documents/' + source.document + '/file',
      httpHeaders: credentials(token),
    })
    let active = true
    task.promise.then((file) => { if (active) setPdf(file) })
      .catch(() => { if (active) setError('Não foi possível abrir o PDF original.') })
    return () => { active = false; void task.destroy() }
  }, [source.document, token])

  useEffect(() => {
    const surface = canvas.current
    if (!pdf || !surface) return
    let active = true
    let cancel = () => {}
    setReady(false)
    setHighlight(undefined)
    setError('')
    pdf.getPage(page).then((original) => {
      if (!active) return
      const viewport = original.getViewport({scale: 1.5})
      surface.width = viewport.width
      surface.height = viewport.height
      const task = original.render({canvas: surface, viewport})
      cancel = () => task.cancel()
      return task.promise.then(async () => {
        if (!active) return
        setReady(true)
        if (page !== source.page || !source.quote) return
        const text = await original.getTextContent().catch(() => undefined)
        if (!active || !text) return
        const normalize = (value: string) => value.trim().replace(/\s+/g, ' ')
        const items = text.items.filter((item) => 'str' in item && normalize(item.str) === normalize(source.quote!))
        const line = items.length === 1 ? items[0] : undefined
        if (!line || !('transform' in line) || line.dir !== 'ltr') return
        const [a, b, c, d, x, y] = Util.transform(viewport.transform, line.transform)
        if (Math.abs(b) > 0.1 || Math.abs(c) > 0.1 || a <= 0) return
        const height = Math.abs(d)
        setHighlight({left: (100 * x / viewport.width) + '%', top: (100 * (y - height) / viewport.height) + '%',
          width: (100 * line.width * viewport.scale / viewport.width) + '%', height: (115 * height / viewport.height) + '%'})
      })
    }).catch(() => { if (active) setError('Não foi possível renderizar a página.') })
    return () => { active = false; cancel() }
  }, [pdf, page, source.page, source.quote])

  return <dialog ref={dialog} onCancel={close} aria-label="Visualizador de evidência">
    <div className="dialog-header">
      <div><h2>{source.name}</h2><p>{source.section ?? 'Documento original'}{source.printed ? ' · Página impressa ' + source.printed : ''}</p></div>
      <button className="icon" onClick={close} aria-label="Fechar visualizador"><X size={21}/></button>
    </div>
    {source.quote && <blockquote>{source.quote}</blockquote>}
    <div className="pdf-nav">
      <button className="icon" aria-label="Página anterior" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft size={19}/></button>
      <span>Página {page}{pdf ? ' de ' + pdf.numPages : ''}</span>
      <button className="icon" aria-label="Próxima página" disabled={!pdf || page >= pdf.numPages} onClick={() => setPage(page + 1)}><ChevronRight size={19}/></button>
    </div>
    <div className="pdf-surface">{error ? <p role="alert">{error}</p> : !ready && <p role="status">Carregando página…</p>}
      <div className="pdf-page" hidden={!ready}>
        <canvas ref={canvas} aria-label={'Página ' + page + ' do PDF'}/>
        {highlight && <span className="pdf-highlight" aria-hidden="true" style={highlight}/>}
      </div>
    </div>
  </dialog>
}

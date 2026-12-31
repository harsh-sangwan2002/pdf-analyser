import { memo, useCallback, useEffect, useRef, useState } from 'react'
import * as pdfjs from 'pdfjs-dist'
import type { PDFDocumentProxy, PDFPageProxy, RenderTask } from 'pdfjs-dist'
import type { Bbox } from './api'
import { Icon } from './Icon'

pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).href

export type Mark = { page: number; bbox: Bbox; strong?: boolean }
export type Target = { page: number; bbox?: Bbox; key: number }

/** Draws only the pages near the viewport and fetches only the parts of the file they need. */
export function Viewer({ id, marks, target }: { id: string; marks: Mark[]; target: Target | null }) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null)
  const [ratio, setRatio] = useState(1.414)
  const [error, setError] = useState(false)
  const [zoom, setZoom] = useState(1)
  const [current, setCurrent] = useState(1)
  const [width, setWidth] = useState(0)  // pages are redrawn sharply when the pane changes size
  const scroller = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let timer = 0
    const o = new ResizeObserver(([e]) => { const w = Math.round(e.contentRect.width); clearTimeout(timer); timer = window.setTimeout(() => { if (w) setWidth(w) }, 150) })
    o.observe(scroller.current!)
    return () => { clearTimeout(timer); o.disconnect() }
  }, [])

  // keep the same place on the page when zooming
  const zoomTo = (to: number) => {
    const s = scroller.current!, at = (s.scrollTop + s.clientHeight / 2) / s.scrollHeight
    setZoom(Math.min(3, Math.max(0.5, to)))
    requestAnimationFrame(() => { s.scrollTop = at * s.scrollHeight - s.clientHeight / 2 })
  }

  useEffect(() => {
    let gone = false
    const open = (whole: boolean) => pdfjs.getDocument({
      disableRange: whole, url: `/api/documents/${id}/file`, disableAutoFetch: true, disableStream: true, rangeChunkSize: 262144,
      cMapUrl: __PDFJS__ + 'cmaps/', cMapPacked: true, standardFontDataUrl: __PDFJS__ + 'standard_fonts/', wasmUrl: __PDFJS__ + 'wasm/', iccUrl: __PDFJS__ + 'iccs/',
    })
    let task = open(false)
    const show = async () => {
      const d = await task.promise, v = (await d.getPage(1)).getViewport({ scale: 1 })
      if (!gone) { setRatio(v.height / v.width); setDoc(d) }
    }
    // if fetching it in parts fails, fetch all of it
    show().catch(() => { if (gone) return; task.destroy(); task = open(true); return show() }).catch(() => { if (!gone) setError(true) })
    return () => { gone = true; task.destroy() }
  }, [id])

  useEffect(() => {
    const root = scroller.current
    if (!doc || !target || !root) return
    let tries = 0, timer = 0
    const go = () => {
      const el = root.querySelector<HTMLElement>(`[data-page="${target.page}"]`)
      if (!el) return
      const h = Number(el.dataset.h) || 0
      const y = target.bbox && h ? (target.bbox[1] / h) * el.clientHeight - root.clientHeight * 0.35 : -12
      root.scrollTo({ top: Math.max(0, el.offsetTop + y) })
      // a page's true height is known only once it has loaded, so settle again shortly after
      if (tries++ < 6) timer = window.setTimeout(go, 120)
    }
    const stop = () => { clearTimeout(timer); tries = 99 }
    root.addEventListener('wheel', stop, { passive: true, once: true })
    root.addEventListener('touchstart', stop, { passive: true, once: true })
    go()
    return () => { clearTimeout(timer); root.removeEventListener('wheel', stop); root.removeEventListener('touchstart', stop) }
  }, [doc, target])

  const seen = useCallback((n: number) => setCurrent(n), [])

  return (
    <aside className="viewer" aria-label="PDF pages">
      <div className="viewbar">
        <span>{doc ? <>Page <b>{current}</b> of {doc.numPages}</> : error ? 'PDF' : 'Opening the PDF'}</span>
        <button className="iconbtn" onClick={() => zoomTo(zoom / 1.25)} aria-label="Zoom out"><Icon name="minus" /></button>
        <button className="zoom" onClick={() => zoomTo(1)} aria-label="Fit width" title="Fit width">{Math.round(zoom * 100)}%</button>
        <button className="iconbtn" onClick={() => zoomTo(zoom * 1.25)} aria-label="Zoom in"><Icon name="plus" /></button>
        <a className="iconbtn" href={`/api/documents/${id}/file`} download aria-label="Download PDF" title="Download PDF"><Icon name="download" /></a>
      </div>
      <div className="sheets" ref={scroller}>
        {error && <p className="alert">The PDF could not be displayed. You can still ask about it.</p>}
        {!doc && !error && <div className="sheet blank" />}
        {doc && Array.from({ length: doc.numPages }, (_, i) => (
          <Sheet key={i} doc={doc} n={i + 1} ratio={ratio} zoom={zoom} width={width} root={scroller} onSeen={seen} marks={marks} />
        ))}
      </div>
    </aside>
  )
}

const Sheet = memo(function Sheet({ doc, n, ratio, zoom, width, root, onSeen, marks }: {
  doc: PDFDocumentProxy; n: number; ratio: number; zoom: number; width: number; root: React.RefObject<HTMLDivElement | null>; onSeen: (n: number) => void; marks: Mark[]
}) {
  const el = useRef<HTMLDivElement>(null)
  const [near, setNear] = useState(false)
  const [size, setSize] = useState<[number, number] | null>(null)

  useEffect(() => {
    const a = new IntersectionObserver(e => setNear(e[e.length - 1].isIntersecting), { root: root.current, rootMargin: '600px 0px' })
    const b = new IntersectionObserver(e => e[e.length - 1].isIntersecting && onSeen(n), { root: root.current, rootMargin: '-45% 0px -50% 0px' })
    a.observe(el.current!); b.observe(el.current!)
    return () => { a.disconnect(); b.disconnect() }
  }, [n, root, onSeen])

  useEffect(() => {
    if (!near) return
    let page: PDFPageProxy | null = null, task: RenderTask | null = null, dead = false
    const canvas = document.createElement('canvas')
    const draw = async () => {
      page = await doc.getPage(n)
      if (dead) return
      const base = page.getViewport({ scale: 1 })
      setSize([base.width, base.height])
      const across = el.current!.clientWidth
      if (!across) return  // hidden; drawn when it is shown
      const viewport = page.getViewport({ scale: (across / base.width) * Math.min(window.devicePixelRatio || 1, 2) })
      canvas.width = viewport.width; canvas.height = viewport.height
      task = page.render({ canvas, viewport })
      await task.promise
      if (!dead) el.current!.querySelector('.ink')!.replaceChildren(canvas)
    }
    draw().catch(() => { /* cancelled, or a page pdf.js cannot draw: the sheet stays blank */ })
    return () => { dead = true; task?.cancel(); canvas.width = canvas.height = 0; canvas.remove(); page?.cleanup() }
  }, [near, doc, n, zoom, width])

  const [w, h] = size ?? [0, 0]
  return (
    <div className="sheet" ref={el} data-page={n} data-h={h || undefined} style={{ width: `${zoom * 100}%`, aspectRatio: size ? `${w} / ${h}` : `1 / ${ratio}` }}>
      <div className="ink" />
      {near && size && marks.filter(m => m.page === n).map((m, i) => (
        <i key={i} className={m.strong ? 'mark strong' : 'mark'} style={{
          left: `${((m.bbox[0] - 2) / w) * 100}%`, top: `${((m.bbox[1] - 1) / h) * 100}%`,
          width: `${((m.bbox[2] - m.bbox[0] + 4) / w) * 100}%`, height: `${((m.bbox[3] - m.bbox[1] + 2) / h) * 100}%`,
        }} />
      ))}
    </div>
  )
})

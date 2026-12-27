import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError, ask, keepReading, money, niceDay, plural, pollEvery, titled, toQuery, type Answer, type Bbox, type Doc, type Fact, type Filters, type Me, type Overview, type Person, type Source, type Tx } from './api'
import { Loading, navigate } from './App'
import { AskBox } from './AskBox'
import { Icon, type IconName } from './Icon'
import { Confirm, Progress, Unlock } from './Library'
import { Markdown } from './Markdown'
import { StatementView } from './StatementView'
import { Viewer, type Mark, type Target } from './Viewer'

type Live = { question: string; text: string; status: string; error?: string }
type Goto = (page: number, bboxes?: Bbox[], txId?: number | null) => void

export function DocPage({ id, me }: { id: string; me: Me }) {
  const [doc, setDoc] = useState<Doc | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => api<Doc>('/documents/' + id).then(d => { setDoc(d); setError('') }, e => setError(e.message)), [id])
  useEffect(() => { load() }, [load])
  const waiting = doc?.status === 'queued' || doc?.status === 'processing'
  const reading = doc?.status === 'ready' && doc.overview === null
  useEffect(() => {
    if (!waiting && !reading) return
    const tick = () => { keepReading(id); load() }
    keepReading(id)
    const t = setInterval(tick, pollEvery(waiting ? 500 : 1500))
    return () => clearInterval(t)
  }, [id, waiting, reading, load])
  useEffect(() => { if (doc) document.title = (doc.overview?.title || doc.name) + ' · PDF Analyser' }, [doc?.name, doc?.overview?.title])

  if (doc?.status === 'ready') return <Ready doc={doc} me={me} />
  if (!doc && !error) return <Loading text="Opening the document" />
  return (
    <main className="center">
      {doc?.status === 'needs_password' ? <Unlock key={doc.error} d={doc} onSent={load} />
        : waiting ? <div className="card waiting"><span className="bubble"><Icon name="file" size={24} /></span><h1>{doc!.name}</h1><Progress d={doc!} /><p className="muted">Short files take a few seconds. Scanned pages take longer.</p></div>
          : <><Icon name="alert" size={28} /><h1>{doc ? doc.name : 'This document could not be opened'}</h1><p className="bad" role="alert">{doc?.error ?? error}</p></>}
      <button className="btn ghost" onClick={() => navigate('/')}><Icon name="back" />Your documents</button>
    </main>
  )
}

type Pane = 'ask' | 'more' | 'pdf'
const wide = () => matchMedia('(min-width: 900px)').matches

function Ready({ doc, me }: { doc: Doc; me: Me }) {
  const meta = doc.meta!, stmt = meta.statement
  const [history, setHistory] = useState<Answer[]>(doc.history ?? [])
  const [live, setLive] = useState<Live | null>(null)
  const [pane, setPane] = useState<Pane>('ask')          // on a phone this can be the PDF; beside it on a larger screen
  const [showPdf, setShowPdf] = useState(wide)           // larger screens only
  const [filters, setFilters] = useState<Filters>({})
  const [tab, setTab] = useState<'transactions' | 'people'>('transactions')
  const [rows, setRows] = useState<Tx[]>([])
  const [selected, setSelected] = useState<{ txId: number | null; marks: Mark[] } | null>(null)
  const [target, setTarget] = useState<Target | null>(null)
  const [opened, setOpened] = useState(wide)             // the PDF is fetched the first time it is on screen
  const [clearing, setClearing] = useState(false)
  const [atEnd, setAtEnd] = useState(true)
  const [split, setSplit] = useState(() => Number(localStorage.getItem('split')) || 50)
  const stopper = useRef<AbortController | null>(null)
  const latest = useRef<Live | null>(null)
  const count = useRef(0)
  const work = useRef<HTMLDivElement>(null)
  const page = useRef<HTMLDivElement>(null)
  latest.current = live
  const view = pane === 'pdf' ? 'ask' : pane

  useEffect(() => () => stopper.current?.abort(), [])
  const toEnd = useCallback((smooth = false) => requestAnimationFrame(() => work.current?.scrollTo({ top: work.current.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })), [])
  useEffect(() => { if (view === 'ask' && history.length) toEnd() }, [view])
  // follow the conversation as it grows, unless the reader has scrolled up
  const talking = history.length > 0 || !!live
  useEffect(() => {
    const w = work.current, t = w?.querySelector('.talk')
    if (!w || !t || !talking) return
    let before = w.scrollHeight
    const grew = new ResizeObserver(() => {
      if (before - w.scrollTop - w.clientHeight < 120) w.scrollTo({ top: w.scrollHeight })  // was at the end until it grew
      before = w.scrollHeight
    })
    grew.observe(t)
    return () => grew.disconnect()
  }, [view, talking])

  const goto = useCallback<Goto>((n, bboxes, txId = null) => {
    setTarget({ page: n, bbox: bboxes?.[0], key: count.current++ })
    setSelected(bboxes?.length ? { txId, marks: bboxes.map(bbox => ({ page: n, bbox, strong: txId !== null })) } : null)
    setOpened(true); setShowPdf(true)
    if (!wide()) setPane('pdf')
  }, [])

  const run = useCallback(async (question: string) => {
    stopper.current?.abort()
    const ac = (stopper.current = new AbortController())
    const mine = (f: (l: Live) => Live | null) => { if (stopper.current === ac) setLive(l => l && f(l)) }
    const fail = (error: string) => mine(() => ({ question, text: '', status: '', error }))
    setPane('ask'); setLive({ question, text: '', status: '' }); toEnd()
    let done = false
    try {
      await ask(doc.id, question, e => {
        if (e.type === 'answer') { done = true; mine(() => null); setHistory(h => [...h, e.answer]) }
        else if (e.type === 'text') mine(l => ({ ...l, text: l.text + e.text, status: '' }))
        else if (e.type === 'reset') mine(l => ({ ...l, text: '' }))
        else if (e.type === 'status') mine(l => ({ ...l, status: e.text }))
        else { done = true; fail(e.message) }
      }, ac.signal)
      if (!done) fail('The connection dropped before the answer finished.')
    } catch (e) {
      if ((e as Error).name !== 'AbortError') fail((e as ApiError).status === undefined ? 'The connection dropped before the answer finished.' : (e as Error).message)
    }
  }, [doc.id, toEnd])
  const stop = () => {
    const l = latest.current
    stopper.current?.abort(); stopper.current = null
    setLive(null)
    if (l?.text.trim()) setHistory(h => [...h, { question: l.question, kind: 'ai', text: l.text, note: 'You stopped this answer before it was finished.' }])
  }

  const drag = (e: React.PointerEvent) => {
    e.preventDefault()
    const bar = e.currentTarget as HTMLElement, box = page.current!.getBoundingClientRect()
    bar.setPointerCapture(e.pointerId)
    let at = split
    const move = (m: PointerEvent) => { at = Math.min(70, Math.max(30, ((m.clientX - box.left) / box.width) * 100)); setSplit(at) }
    const up = () => { bar.removeEventListener('pointermove', move); localStorage.setItem('split', String(Math.round(at))) }
    bar.addEventListener('pointermove', move)
    bar.addEventListener('lostpointercapture', up, { once: true })
  }

  const openTable = (a: Answer) => { setFilters(a.filters ?? {}); setTab(a.show === 'people' ? 'people' : 'transactions'); setSelected(null); setPane('more') }
  const filtering = view === 'more' && Object.keys(filters).some(k => k !== 'sort')
  const marks = useMemo<Mark[]>(() => [...(stmt && filtering ? rows.map(r => ({ page: r.page, bbox: r.bbox })) : []), ...(selected?.marks ?? [])], [rows, filtering, selected, stmt])
  const hasMore = !!stmt || !!meta.facts.field || !!meta.outline?.length
  const said = me.ai === 'claude' ? 'Answers are written by Claude, which is sent this document’s text.'
    : me.engine === 'tuned' ? 'Answers come from a small model running on this site’s own server. Check the linked page before relying on one.'
      : me.ai === 'local' ? 'Answers come from a small model on this computer, so nothing leaves it. Check the linked page before relying on one.'
        : 'No language model is connected, so you will see the closest parts of the document instead of a written answer.'
  const tabs: [Pane, string, IconName][] = [['ask', 'Ask', 'chat'], ...(hasMore ? [['more', stmt ? 'Transactions' : 'Details', 'list'] as [Pane, string, IconName]] : []), ['pdf', 'PDF', 'file']]

  return (
    <div ref={page} className={`docpage pane-${pane}` + (showPdf ? ' split' : '')} style={{ '--split': `${split}%` } as React.CSSProperties}>
      <header className="dochead">
        <button className="iconbtn" onClick={() => navigate('/')} aria-label="Your documents" title="Your documents"><Icon name="back" size={20} /></button>
        <div className="name"><h1 title={doc.name}>{doc.name}</h1>
          <span className="muted">{plural(doc.pages ?? 0, 'page')}{meta.ocr_pages > 0 && `, ${meta.ocr_pages} scanned`}</span></div>
        <nav className={'tabs' + (hasMore ? '' : ' lone')} aria-label="View">{tabs.map(([k, label, icon]) => (
          <button key={k} className={'tab-' + k} aria-pressed={pane === k} onClick={() => { setPane(k); if (k === 'pdf') setOpened(true) }}><Icon name={icon} /><span>{label}</span></button>))}</nav>
        <button className="btn toviewer" aria-pressed={showPdf} onClick={() => { setOpened(true); setShowPdf(!showPdf) }}><Icon name="sidebar" />{showPdf ? 'Hide PDF' : 'Show PDF'}</button>
      </header>

      {opened && <Viewer id={doc.id} marks={marks} target={target} />}
      {showPdf && <div className="divider" role="separator" aria-orientation="vertical" aria-label="Resize the PDF" aria-valuenow={Math.round(split)} aria-valuemin={30} aria-valuemax={70} tabIndex={0} onPointerDown={drag}
        onKeyDown={e => { const d = e.key === 'ArrowLeft' ? -4 : e.key === 'ArrowRight' ? 4 : 0; if (d) setSplit(x => Math.min(70, Math.max(30, x + d))) }} />}

      <main className="work" ref={work} onScroll={e => { const w = e.currentTarget; setAtEnd(w.scrollHeight - w.scrollTop - w.clientHeight < 160) }}>
        {view === 'ask' ? <>
          <div className="talk">
            <About doc={doc} me={me} run={run} />
            {meta.skipped_pages > 0 && <p className="alert">{plural(meta.skipped_pages, 'scanned page')} could not be read because the scan is very long.</p>}
            {history.map((a, i) => <Turn key={a.id ?? 'n' + i} a={a} doc={doc} goto={goto} run={run} openTable={openTable} active={selected?.marks[0]} />)}
            <div aria-live="polite">
              {live && <article className="turn">
                <p className="q">{live.question}</p>
                {live.error ? <p className="alert">{live.error} <button className="link" onClick={() => run(live.question)}>Try again</button></p> : <>
                  {live.text && <Markdown text={live.text} onPage={goto} />}
                  {(live.status || !live.text) && <p className="thinking"><i /><i /><i /><span>{live.status || 'Thinking'}</span></p>}</>}
              </article>}
            </div>
            {history.length > 0 && !live && <button className="link quiet" onClick={() => setClearing(true)}>Clear conversation</button>}
          </div>
          <div className="dock">
            {!atEnd && talking && <button className="iconbtn jump" aria-label="Go to the latest answer" onClick={() => toEnd(true)}><Icon name="down" /></button>}
            <AskBox busy={!!live && !live.error} onAsk={run} onStop={stop} />
            <p className="hint">{said}</p>
          </div>
        </> : <div className="panel">
          {stmt ? <StatementView doc={doc} filters={filters} setFilters={f => { setFilters(f); setSelected(null) }} tab={tab} setTab={setTab}
            selected={selected?.txId ?? null} onSelect={t => goto(t.page, [t.bbox], t.id)} onRows={setRows} /> : <Details doc={doc} goto={goto} />}
        </div>}
      </main>
      {clearing && <Confirm title="Clear this conversation?" action="Clear" onClose={() => setClearing(false)} onYes={async () => { await api(`/documents/${doc.id}/history`, { method: 'DELETE' }); setHistory([]) }}>
        All questions and answers for this document will be removed.</Confirm>}
    </div>
  )
}

/** What the document is, before any question is asked. */
function About({ doc, me, run }: { doc: Doc; me: Me; run: (q: string) => void }) {
  const o = doc.overview as Overview | null
  const box = (title: string, body: React.ReactNode) => <section className="overview card"><h2>{title}</h2>{body}</section>
  if (doc.meta!.empty) return box(doc.name, <p>No text could be read from this PDF, so there is nothing to ask about. You can still view it.</p>)
  if (o === null) return box(doc.name, <><p className="thinking" role="status"><i /><i /><i /><span>Writing a summary. You can ask questions already.</span></p></>)
  if (!o.about) return box(doc.name, <p>{me.ai ? 'A summary could not be written for this document, but you can ask about it.' : `${plural(doc.pages ?? 0, 'page')}, ready for questions.`}</p>)
  return <>
    {box(o.title || doc.name, <>
      <p>{o.about}</p>
      {o.points.length > 0 && <><h3>Key points</h3><ul className="points">{o.points.map((p, i) => <li key={i}>{p}</li>)}</ul></>}
    </>)}
    {o.questions.length > 0 && <div className="starters" aria-label="Suggested questions">{o.questions.map(q => <button key={q} onClick={() => run(q)}>{q}</button>)}</div>}
  </>
}

function Turn({ a, doc, goto, run, openTable, active }: { a: Answer; doc: Doc; goto: Goto; run: (q: string) => void; openTable: (a: Answer) => void; active?: Mark }) {
  // answers saved by the first version have a headline and detail instead of a sentence
  const text = a.text ?? [a.headline, a.detail].filter(Boolean).join('. ')
  const swap = (s: string) => a.unknown && a.question.toLowerCase().includes(a.unknown.toLowerCase())
    ? a.question.replace(new RegExp(a.unknown.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'), titled(s)) : titled(s)
  const sources: Source[] = a.sources?.length ? a.sources : a.row ? [{ page: a.row.page, text: a.row.descr, bboxes: [a.row.bbox] }]
    : a.kind === 'facts' && a.fact === 'field' ? (a.items ?? []).slice(0, 6).map(f => ({ page: f.page, text: `${f.label}: ${f.value}`, bboxes: [f.bbox] })) : []
  const listed = a.kind === 'transactions' && !a.row && (a.limit || Object.keys(a.filters ?? {}).length > 0 || a.show === 'people')
  return (
    <article className="turn">
      <p className="q">{a.question}</p>
      <Markdown text={text} onPage={goto} />
      {a.note && <p className="hint">{a.note}</p>}
      {listed && <Rows a={a} doc={doc} goto={goto} openTable={openTable} />}
      {a.suggestions && <div className="starters">{a.suggestions.map(s => <button key={s} onClick={() => run(swap(s))}>{titled(s)}</button>)}</div>}
      {a.passages && <ol className="passages">{a.passages.map((p, i) => <li key={i}><button className="cite" onClick={() => goto(p.page, p.bboxes)}>Page {p.page}</button><p>{p.text}</p></li>)}</ol>}
      {a.kind === 'facts' && a.fact !== 'field' && <FactList a={a} doc={doc} goto={goto} />}
      <div className="sources">{sources.map((s, i) => (
        <button key={i} title={s.text} className={'cite' + (active && active.page === s.page && active.bbox === s.bboxes[0] ? ' on' : '')} onClick={() => goto(s.page, s.bboxes)}>Page {s.page}</button>))}
        {text && <Copy text={text} />}</div>
    </article>
  )
}

function Copy({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  const copy = () => navigator.clipboard?.writeText(text.replace(/\*\*/g, '')).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) }, () => {})
  return <button className="iconbtn copy" onClick={copy} aria-label={done ? 'Copied' : 'Copy answer'} title={done ? 'Copied' : 'Copy answer'}><Icon name={done ? 'check' : 'copy'} size={15} /></button>
}

/** The first few transactions or people behind an answer, with a way to all of them. */
function Rows({ a, doc, goto, openTable }: { a: Answer; doc: Doc; goto: Goto; openTable: (a: Answer) => void }) {
  const cur = doc.meta!.statement!.currency, people = a.show === 'people', n = Math.min(a.limit ?? 5, 10)
  const [rows, setRows] = useState<Tx[]>([]), [who, setWho] = useState<Person[]>([]), [total, setTotal] = useState(0)
  useEffect(() => {
    const q = toQuery(a.filters ?? {})
    if (people) api<Person[]>(`/documents/${doc.id}/people?${q}`).then(p => {
      const size = (x: Person) => (a.filters?.direction === 'out' ? x.sum_out : a.filters?.direction === 'in' ? x.sum_in : x.sum_in + x.sum_out)
      setWho([...p].sort((x, y) => size(y) - size(x)).slice(0, n)); setTotal(p.length)
    }, () => {})
    else api<{ rows: Tx[]; summary: { n: number } }>(`/documents/${doc.id}/transactions?limit=${n}&${q}`).then(r => { setRows(r.rows); setTotal(r.summary.n) }, () => {})
  }, [a, doc.id])
  if (!rows.length && !who.length) return null
  return (
    <div className="mini">
      <div className="scroll"><table className="tx"><tbody>
        {rows.map(r => <tr key={r.id} onClick={() => goto(r.page, [r.bbox], r.id)}>
          <td className="day">{niceDay(r.day)}</td><td><button className="rowlink" aria-label={`Show on page ${r.page}`}>{r.party ? titled(r.party) : r.descr.slice(0, 60)}</button></td>
          <td className={'num' + (r.credit ? ' in' : '')}>{money(r.amount, cur)} {r.credit === 1 ? 'in' : r.credit === 0 ? 'out' : ''}</td></tr>)}
        {who.map(p => <tr key={p.party} onClick={() => openTable({ ...a, show: undefined, filters: { ...a.filters, party: p.party } })}>
          <td><button className="rowlink">{titled(p.party)}</button></td>
          <td className="num in">{p.sum_in > 0 && `${money(p.sum_in, cur)} in`}</td><td className="num">{p.sum_out > 0 && `${money(p.sum_out, cur)} out`}</td></tr>)}
      </tbody></table></div>
      <button className="link" onClick={() => openTable(a)}>{total > n && !a.limit ? `See all ${total.toLocaleString()} in the table` : 'Open in the table'}</button>
    </div>
  )
}

function FactList({ a, doc, goto }: { a: Answer; doc: Doc; goto: Goto }) {
  const [all, setAll] = useState<Fact[] | null>(null)
  const [limit, setLimit] = useState(10)
  const items = all ?? a.items ?? [], total = Math.max(doc.meta!.facts[a.fact!] ?? 0, items.length)
  const more = async () => {
    try {
      if (items.length < total && !all) setAll(await api<Fact[]>(`/documents/${doc.id}/facts/${a.fact}`))
      setLimit(l => l + 200)
    } catch { /* the button stays, to try again */ }
  }
  if (!items.length) return null
  return <>
    <ul className="facts">{items.slice(0, limit).map((f, i) => (
      <li key={i}><button className="rowlink" onClick={() => goto(f.page, [f.bbox])}>{f.value}</button><small>{f.label || (f.context === f.value ? '' : f.context)}</small><span>p. {f.page}</span></li>))}</ul>
    {limit < total && <button className="btn small" onClick={more}>Show more ({(total - Math.min(limit, items.length)).toLocaleString()} left)</button>}
  </>
}

function Details({ doc, goto }: { doc: Doc; goto: Goto }) {
  const [fields, setFields] = useState<Fact[]>([])
  const outline = doc.meta!.outline ?? []
  useEffect(() => { if (doc.meta!.facts.field) api<Fact[]>(`/documents/${doc.id}/facts/field`).then(setFields, () => {}) }, [doc.id])
  return <>
    {fields.length > 0 && <section className="fields card"><h2>Labelled details</h2>
      <dl>{fields.slice(0, 60).map((f, i) => <div key={i}><dt>{f.label}</dt><dd><button className="rowlink" onClick={() => goto(f.page, [f.bbox])}>{f.value}</button></dd></div>)}</dl></section>}
    {outline.length > 0 && <section className="outline card"><h2>Contents</h2>
      <ul>{outline.map((o, i) => <li key={i} style={{ paddingLeft: 12 + o.level * 16 }}><button className="rowlink" onClick={() => goto(o.page)}>{o.title}</button><span>{o.page}</span></li>)}</ul></section>}
  </>
}

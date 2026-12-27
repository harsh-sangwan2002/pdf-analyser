import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { ago, api, keepReading, niceDay, plural, pollEvery, size, upload, type Doc, type Me } from './api'
import { Brand, navigate } from './App'
import { Icon } from './Icon'

type Sending = { key: number; name: string; progress: number; error?: string }
const busy = (d: Doc) => d.status === 'queued' || d.status === 'processing'

export function Library({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  const [docs, setDocs] = useState<Doc[] | null>(null)
  const [sending, setSending] = useState<Sending[]>([])
  const [error, setError] = useState('')
  const [over, setOver] = useState(false)
  const [find, setFind] = useState('')
  const [deleting, setDeleting] = useState<Doc | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const next = useRef(0)
  const active = useRef(0)

  const load = useCallback(() => api<Doc[]>('/documents').then(d => { setDocs(d); setError('') }, e => setError(e.message)), [])
  useEffect(() => { document.title = 'Your documents · PDF Analyser'; load() }, [load])
  // titles arrive a little after a document is ready, so keep looking until every one is there
  const pending = docs?.filter(d => busy(d) || (d.status === 'ready' && d.overview === null)).map(d => d.id).join(' ')
  const reading = docs?.some(busy)
  useEffect(() => {
    if (!pending) return
    const tick = () => pending.split(' ').slice(0, 2).forEach(keepReading)
    tick()
    const t = setInterval(() => { tick(); load() }, pollEvery(reading ? 900 : 2500))
    return () => clearInterval(t)
  }, [pending, reading, load])

  const send = useCallback(async (files: File[]) => {
    const alone = files.length === 1 && active.current === 0
    // two at a time keeps a big batch from hogging the connection
    const queue = files.map(file => ({ file, key: next.current++ }))
    const added = queue.map(q => ({ key: q.key, name: q.file.name, progress: 0 })) // now, because the queue empties before React draws
    active.current += queue.length
    setSending(s => [...added, ...s.filter(x => !x.error)])
    const patch = (key: number, p: Partial<Sending>) => setSending(s => s.map(x => (x.key === key ? { ...x, ...p } : x)))
    const run = async () => {
      for (let q = queue.shift(); q; q = queue.shift()) {
        const { file, key } = q
        try {
          if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') throw new Error('This is not a PDF file.')
          if (file.size > me.max_mb * 1024 * 1024) throw new Error(`This file is larger than ${me.max_mb} MB.`)
          const d = await upload(file, progress => patch(key, { progress }))
          setSending(s => s.filter(x => x.key !== key))
          if (alone && active.current === 1 && location.pathname === '/') navigate('/d/' + d.id)
          else load()
        } catch (e) { patch(key, { error: (e as Error).message }) } finally { active.current-- }
      }
    }
    await Promise.all([run(), run()])
  }, [me.max_mb, load])

  useEffect(() => {
    // counted on the window, so the highlight cannot get stuck when the pointer leaves over a child element
    let depth = 0
    const files = (e: DragEvent) => e.dataTransfer?.types.includes('Files')
    const enter = (e: DragEvent) => { if (files(e)) { depth++; setOver(true) } }
    const leave = (e: DragEvent) => { if (files(e) && --depth <= 0) { depth = 0; setOver(false) } }
    const hover = (e: DragEvent) => { if (files(e)) e.preventDefault() }
    const drop = (e: DragEvent) => { if (!files(e)) return; e.preventDefault(); depth = 0; setOver(false); const f = [...e.dataTransfer!.files]; if (f.length) send(f) }
    const on = [['dragenter', enter], ['dragleave', leave], ['dragover', hover], ['drop', drop]] as const
    on.forEach(([n, f]) => window.addEventListener(n, f))
    return () => on.forEach(([n, f]) => window.removeEventListener(n, f))
  }, [send])

  const words = find.trim().toLowerCase()
  const shown = docs?.filter(d => !words || `${d.name} ${d.overview?.title ?? ''}`.toLowerCase().includes(words))
  const choose = () => input.current!.click()

  return (
    <div className="library">
      <header className="topbar"><div className="wrap"><Brand /><Account email={me.email!} onSignOut={onSignOut} /></div></header>
      <main className="wrap">
        <div className="pagehead">
          <h1>Your documents</h1>
          {!!docs?.length && <button className="btn primary" onClick={choose}><Icon name="upload" />Upload PDF</button>}
        </div>
        <input ref={input} type="file" accept="application/pdf,.pdf" multiple hidden onChange={e => { const f = [...(e.target.files ?? [])]; e.target.value = ''; if (f.length) send(f) }} />
        {error && <p className="alert" role="alert">{error} <button className="link" onClick={load}>Try again</button></p>}

        {docs?.length === 0 && !sending.length && <button className="dropzone" onClick={choose}>
          <span className="bubble"><Icon name="upload" size={24} /></span>
          <strong>Upload your first PDF</strong>
          <span>Drop a file here or click to choose one. Up to {me.max_mb} MB. Scans and password-protected files work too.</span>
        </button>}

        {sending.length > 0 && <ul className="files card" aria-label="Uploads">{sending.map(s => (
          <li key={s.key} className="file"><span className="thumb"><Icon name={s.error ? 'alert' : 'file'} /></span>
            <span className="what"><b>{s.name}</b>{s.error ? <span className="bad" role="alert">{s.error}</span> : <Bar value={s.progress} label={s.progress >= 1 ? 'Finishing' : `Uploading, ${Math.round(s.progress * 100)}%`} />}</span>
            {s.error && <button className="iconbtn" aria-label={`Dismiss ${s.name}`} onClick={() => setSending(x => x.filter(y => y.key !== s.key))}><Icon name="close" /></button>}</li>))}</ul>}

        {docs === null && !error && <ul className="files card" aria-hidden="true">{[0, 1, 2].map(i => <li key={i} className="file"><span className="thumb" /><span className="what"><i className="ghostline" /><i className="ghostline short" /></span></li>)}</ul>}
        {!!docs?.length && <>
          {docs.length > 5 && <label className="searchbox"><Icon name="search" /><input type="search" value={find} onChange={e => setFind(e.target.value)} placeholder="Search your documents" aria-label="Search your documents" /></label>}
          <ul className="files card">{shown!.map(d => <Row key={d.id} d={d} onDelete={() => setDeleting(d)} />)}
            {!shown!.length && <li className="empty">No documents match “{find}”.</li>}</ul>
          <p className="muted tip">Drop PDFs anywhere on this page to add them.</p>
        </>}
      </main>
      {over && <div className="dropping"><div><Icon name="upload" size={32} /><strong>Drop to upload</strong></div></div>}
      {deleting && <Confirm title="Delete this document?" action="Delete" onClose={() => setDeleting(null)}
        onYes={async () => { await api('/documents/' + deleting.id, { method: 'DELETE' }); setDocs(x => x && x.filter(y => y.id !== deleting.id)) }}>
        <b>{deleting.name}</b> and its questions and answers will be removed for good.</Confirm>}
    </div>
  )
}

function Account({ email, onSignOut }: { email: string; onSignOut: () => void }) {
  return <div className="account"><span className="avatar" aria-hidden="true">{email[0].toUpperCase()}</span><span className="email" title={email}>{email}</span>
    <button className="btn ghost" onClick={onSignOut}><Icon name="out" /><span className="label">Sign out</span></button></div>
}

function Row({ d, onDelete }: { d: Doc; onDelete: () => void }) {
  const s = d.meta?.statement
  const title = d.overview?.title
  return (
    <li className="file">
      <a href={'/d/' + d.id} onClick={e => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); navigate('/d/' + d.id) } }}>
        <span className={'thumb' + (s ? ' green' : '')}><Icon name={d.status === 'needs_password' ? 'lock' : d.status === 'failed' ? 'alert' : s ? 'bank' : 'file'} /></span>
        <span className="what"><b>{d.name}</b>
          {busy(d) ? <Progress d={d} /> : d.status === 'needs_password' ? <span className="warn">Needs its password to open</span>
            : d.status === 'failed' ? <span className="bad">{d.error}</span>
              : <span className="muted">{s ? `${plural(s.count, 'transaction')}${s.first_day ? `, ${niceDay(s.first_day)} to ${niceDay(s.last_day)}` : ''}` : title && title !== d.name ? title : d.overview === null ? 'Writing a summary' : 'Ready'}</span>}
        </span>
        <span className="meta">{d.pages ? plural(d.pages, 'page') : ''}</span><span className="meta">{size(d.size)}</span><span className="meta">{ago(d.created)}</span>
      </a>
      <button className="iconbtn" aria-label={`Delete ${d.name}`} title="Delete" onClick={onDelete}><Icon name="trash" /></button>
    </li>
  )
}

export function Confirm({ title, action, children, onYes, onClose }: { title: string; action: string; children: React.ReactNode; onYes: () => Promise<void>; onClose: () => void }) {
  const box = useRef<HTMLDialogElement>(null)
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)
  useEffect(() => { box.current?.showModal() }, [])
  const yes = async () => {
    setWorking(true); setError('')
    try { await onYes(); onClose() } catch (e) { setError((e as Error).message); setWorking(false) }
  }
  return (
    <dialog ref={box} className="dialog" onClose={onClose} onClick={e => e.target === box.current && box.current?.close()}>
      <div><h2>{title}</h2><p>{children}</p>{error && <p className="alert" role="alert">{error}</p>}
        <div className="actions"><button className="btn" onClick={() => box.current?.close()} autoFocus>Cancel</button><button className="btn danger" disabled={working} onClick={yes}>{action}</button></div></div>
    </dialog>
  )
}

export function Bar({ value, label }: { value: number; label: string }) {
  return <span className="bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)} aria-label={label}><em>{label}</em><i><u style={{ width: `${Math.max(3, value * 100)}%` }} /></i></span>
}

export function Progress({ d }: { d: Doc }) {
  if (d.status === 'queued') return <Bar value={0} label={d.ahead ? `Waiting, ${plural(d.ahead, 'file')} ahead` : 'Starting'} />
  return <Bar value={d.pages ? d.done_pages / d.pages : 0} label={d.done_pages ? `Read ${d.done_pages} of ${plural(d.pages ?? 0, 'page')}` : 'Reading'} />
}

export function Unlock({ d, onSent }: { d: Doc; onSent: () => void }) {
  const [error, setError] = useState(d.error ?? '')
  const [working, setWorking] = useState(false)
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const password = new FormData(e.currentTarget).get('password')
    setWorking(true); setError('')
    try {
      await api(`/documents/${d.id}/password`, { method: 'POST', body: { password } })
      onSent()
    } catch (err) { setError((err as Error).message); setWorking(false) }
  }
  return (
    <form className="auth card" onSubmit={submit}>
      <span className="bubble"><Icon name="lock" size={24} /></span>
      <h2>This PDF is locked</h2>
      <p className="muted">Enter the password you use to open <b>{d.name}</b>. Banks often use your customer ID, date of birth or part of your name.</p>
      <label className="field">PDF password<input name="password" type="password" autoComplete="off" required autoFocus /></label>
      {error && <p className="alert" role="alert">{error}</p>}
      <button className="btn primary wide" disabled={working}>{working ? 'Unlocking…' : 'Unlock'}</button>
      <p className="hint">The password is used once and then discarded. An unlocked copy is kept so you can view it here.</p>
    </form>
  )
}

import { lazy, Suspense, useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, setCloud, type Me } from './api'
import { Icon } from './Icon'
import { Library } from './Library'

const DocPage = lazy(() => import('./DocPage').then(m => ({ default: m.DocPage })))

export function navigate(path: string) {
  history.pushState(null, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function App() {
  const [me, setMe] = useState<Me | null>(null)
  const [path, setPath] = useState(location.pathname)
  const [error, setError] = useState('')
  const load = useCallback(() => api<Me>('/me').then(m => { setCloud(m.cloud); setMe(m); setError('') }, e => setError(e.message)), [])

  useEffect(() => {
    load()
    const pop = () => setPath(location.pathname)
    const out = () => setMe(m => m && { ...m, email: null })
    window.addEventListener('popstate', pop)
    window.addEventListener('signed-out', out)
    return () => { window.removeEventListener('popstate', pop); window.removeEventListener('signed-out', out) }
  }, [load])

  if (error) return <main className="center"><Icon name="alert" size={28} /><p>{error}</p><button className="btn primary" onClick={() => { setError(''); load() }}>Try again</button></main>
  if (!me) return <Loading />
  if (!me.email) return <Landing signups={me.signups} onDone={load} />

  const id = path.match(/^\/d\/([0-9a-f]{32})\/?$/)?.[1]
  const signOut = async () => { await api('/logout', { method: 'POST' }).catch(() => {}); navigate('/'); load() }
  if (id) return <Suspense fallback={<Loading />}><DocPage key={id} id={id} me={me} /></Suspense>
  if (path !== '/') return <main className="center"><h1>Page not found</h1><p>There is nothing at this address.</p><button className="btn primary" onClick={() => navigate('/')}>Go to your documents</button></main>
  return <Library me={me} onSignOut={signOut} />
}

export function Loading({ text = 'Loading' }: { text?: string }) {
  return <main className="center"><span className="spinner" /><p role="status" className="muted">{text}</p></main>
}

export function Brand() {
  return <span className="brand"><img src="/assets/icon.svg" width="28" height="28" alt="" />PDF Analyser</span>
}

function Landing({ signups, onDone }: { signups: boolean; onDone: () => Promise<void> }) {
  const [creating, setCreating] = useState(signups)
  const show = (create: boolean) => { setCreating(create); document.querySelector<HTMLInputElement>('.auth input')?.focus() }
  return (
    <div className="landing">
      <header className="topbar"><div className="wrap">
        <Brand />
        <nav><button className="btn ghost" onClick={() => show(false)}>Sign in</button>{signups && <button className="btn primary small" onClick={() => show(true)}>Create account</button>}</nav>
      </div></header>
      <main>
        <section className="hero wrap">
          <div className="pitch">
            <h1>Understand any PDF in minutes</h1>
            <p>Upload a contract, report or bank statement. Read a short summary, then ask questions in your own words. Every answer links to the page it came from.</p>
            <ul className="ticks">
              <li><Icon name="check" />Contracts, manuals, reports, and scanned pages</li>
              <li><Icon name="check" />Bank statements totalled and checked row by row</li>
              <li><Icon name="check" />Files stay private to your account</li>
            </ul>
          </div>
          <Auth creating={creating} setCreating={signups ? setCreating : undefined} onDone={onDone} />
        </section>
        <section className="wrap"><Preview /></section>
      </main>
      <footer className="wrap foot"><span>PDF Analyser</span><span>Answers can be wrong. Check the linked page before you rely on one.</span></footer>
    </div>
  )
}

function Auth({ creating, setCreating, onDone }: { creating: boolean; setCreating?: (c: boolean) => void; onDone: () => Promise<void> }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [visible, setVisible] = useState(false)
  useEffect(() => setError(''), [creating])
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    setBusy(true); setError('')
    try {
      await api(creating ? '/register' : '/login', { method: 'POST', body: { email: f.get('email'), password: f.get('password') } })
      await onDone()
    } catch (err) { setError((err as Error).message); setBusy(false) }
  }
  return (
    <form className="auth card" onSubmit={submit}>
      <h2>{creating ? 'Create your account' : 'Welcome back'}</h2>
      <p className="muted">{creating ? 'Free, and ready to use straight away.' : 'Sign in to see your documents.'}</p>
      <label className="field">Email<input name="email" type="email" autoComplete="username" placeholder="you@example.com" required /></label>
      <label className="field">Password
        <span className="reveal"><input name="password" type={visible ? 'text' : 'password'} autoComplete={creating ? 'new-password' : 'current-password'} minLength={creating ? 8 : undefined} placeholder={creating ? 'At least 8 characters' : ''} required />
          <button type="button" className="link" onClick={() => setVisible(!visible)} aria-pressed={visible}>{visible ? 'Hide' : 'Show'}</button></span></label>
      {error && <p className="alert" role="alert">{error}</p>}
      <button className="btn primary wide" disabled={busy}>{busy ? 'One moment…' : creating ? 'Create account' : 'Sign in'}</button>
      {setCreating && <p className="switch">{creating ? 'Already have an account?' : 'New here?'} <button type="button" className="link" onClick={() => setCreating(!creating)}>{creating ? 'Sign in' : 'Create an account'}</button></p>}
    </form>
  )
}

/** What the product looks like in use, drawn with the product's own styles. */
function Preview() {
  return (
    <figure className="preview" aria-label="Example: a lease agreement open beside a question and its answer">
      <div className="preview-page" aria-hidden="true">
        <strong>RESIDENTIAL LEASE AGREEMENT</strong>
        <p><b>7. Security deposit.</b> The Tenant shall pay a refundable deposit of Rs. 90,000 before taking possession.</p>
        <p><b>8. Notice.</b> <mark>Either party may end this agreement by giving two months’ written notice.</mark> If the Tenant leaves earlier, one month’s rent is deducted from the deposit.</p>
        <p><b>9. Subletting.</b> The Tenant shall not sublet the premises or offer them for short stays without written consent.</p>
      </div>
      <div className="preview-chat" aria-hidden="true">
        <p className="q">What happens if I move out early?</p>
        <div className="md"><p>You need to give two months’ written notice. If you leave before that, one month’s rent is taken from your deposit.</p></div>
        <div className="sources"><span className="cite">Page 3</span></div>
        <p className="q">Can I list it on Airbnb?</p>
        <div className="md"><p>Not without the owner’s written consent. The lease rules out subletting and short stays.</p></div>
        <div className="sources"><span className="cite">Page 3</span></div>
      </div>
    </figure>
  )
}

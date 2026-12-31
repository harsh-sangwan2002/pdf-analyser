export type Bbox = [number, number, number, number]
export type Statement = {
  currency: string; opening: number | null; closing: number | null; count: number
  verified: number; mismatched: number; first_day: string | null; last_day: string | null; newest_first: boolean
}
export type Doc = {
  id: string; name: string; size: number; status: 'queued' | 'processing' | 'needs_password' | 'ready' | 'failed'
  error: string | null; kind: 'statement' | 'document' | null; pages: number | null; done_pages: number; created: number; ahead?: number
  meta: { statement?: Statement; facts: Record<string, number>; outline?: { title: string; page: number; level: number }[]; ocr_pages: number; skipped_pages: number; empty: boolean } | null
  overview: Overview | null | Record<string, never>  // null: still reading; empty: none available
  history?: Answer[]
}
export type Overview = { title: string; about: string; points: string[]; questions: string[] }
export type Source = { page: number; text: string; bboxes: Bbox[] }
export type Tx = {
  id: number; seq: number; day: string | null; descr: string; ref: string; party: string; amount: number
  credit: 0 | 1 | null; balance: number | null; verified: 0 | 1 | null; page: number; bbox: Bbox
}
export type Summary = { n: number; n_in: number; n_out: number; n_unknown: number; sum_in: number; sum_out: number; n_mismatched: number }
export type Person = { party: string; n: number; sum_in: number; sum_out: number; last_day: string | null }
export type Filters = {
  who?: string[]; party?: string; direction?: 'in' | 'out'; min?: number; max?: number
  date_from?: string; date_to?: string; unverified?: boolean; sort?: string
}
export type Fact = { label: string; value: string; context: string; page: number; bbox: Bbox }
export type Passage = { page: number; text: string; best: string; bboxes: Bbox[] }
export type Answer = {
  id?: number; question: string; kind: 'transactions' | 'facts' | 'passages' | 'suggest' | 'none' | 'ai'
  headline?: string; detail?: string; filters?: Filters; limit?: number | null; row?: Tx; show?: string
  items?: Fact[]; fact?: string; passages?: Passage[]; suggestions?: string[]; unknown?: string; text?: string
  by?: 'claude' | 'local'; sources?: Source[]; note?: string
}
export type Me = { email: string | null; ai: 'claude' | 'local' | null; signups: boolean; reset: boolean; max_mb: number; cloud: boolean; engine: 'mlx' | 'tuned' | null }

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

async function fail(r: Response): Promise<never> {
  let msg = 'Something went wrong. Try again.'
  try {
    const d = (await r.json()).detail
    if (typeof d === 'string') msg = d
  } catch { /* not JSON */ }
  if (r.status === 401 && !r.url.endsWith('/login')) window.dispatchEvent(new Event('signed-out'))
  throw new ApiError(r.status, msg)
}

export async function api<T>(path: string, opts: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<T> {
  let r: Response
  try {
    r = await fetch('/api' + path, {
      method: opts.method ?? 'GET', signal: opts.signal,
      headers: opts.body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError(0, 'Could not reach the server. Check your connection.')
  }
  return r.ok ? r.json() : fail(r)
}

/** Online, files go straight to storage and each document is read while a request for it is open. */
let cloud = false
export const setCloud = (on: boolean) => { cloud = on }
export const pollEvery = (local: number) => (cloud ? Math.max(1500, local) : local)

const asked = new Map<string, number>()
/** Online: ask the server to read this document, unless a request for it is already open. */
export function keepReading(id: string) {
  if (!cloud || (asked.get(id) ?? 0) > Date.now()) return
  asked.set(id, Date.now() + 290_000)
  const again = () => asked.set(id, Date.now() + 5_000)
  api(`/documents/${id}/work`, { method: 'POST' }).then(again, again)
}

export async function upload(file: File, onProgress: (f: number) => void): Promise<Doc> {
  if (!cloud) return send('/api/documents?name=' + encodeURIComponent(file.name), file, {}, onProgress)
  const to = await api<{ id: string; url: string }>('/uploads', { method: 'POST', body: { size: file.size } })
  await send(to.url, file, { 'x-vercel-blob-access': 'private', 'x-api-version': '13' }, onProgress)
  return api<Doc>('/uploads/' + to.id, { method: 'POST', body: { name: file.name } })
}

function send(url: string, file: File, headers: Record<string, string>, onProgress: (f: number) => void): Promise<any> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest()
    x.open('PUT', url)
    x.setRequestHeader('Content-Type', 'application/pdf')
    for (const [k, v] of Object.entries(headers)) x.setRequestHeader(k, v)
    x.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total)
    x.onload = () => {
      let body: any = {}
      try { body = JSON.parse(x.responseText) } catch { /* not JSON */ }
      x.status < 300 ? resolve(body) : reject(new ApiError(x.status, typeof body.detail === 'string' ? body.detail : 'Upload failed. Try again.'))
    }
    x.onerror = () => reject(new ApiError(0, 'Upload failed. Check your connection.'))
    x.send(file)
  })
}

export type AskEvent = { type: 'answer'; answer: Answer } | { type: 'text'; text: string } | { type: 'status'; text: string } | { type: 'reset' } | { type: 'error'; message: string }

export async function ask(id: string, question: string, onEvent: (e: AskEvent) => void, signal: AbortSignal) {
  const r = await fetch(`/api/documents/${id}/ask`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question }), signal,
  })
  if (!r.ok) return fail(r)
  const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += value
    const parts = buf.split('\n\n')
    buf = parts.pop()!
    for (const p of parts) if (p.startsWith('data: ')) onEvent(JSON.parse(p.slice(6)))
  }
}

export function toQuery(f: Filters): string {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(f)) {
    if (v === undefined || v === null || v === '' || v === false) continue
    if (Array.isArray(v)) v.forEach(x => p.append(k, x))
    else p.set(k, String(v))
  }
  return p.toString()
}

const SYMBOL: Record<string, string> = { INR: '₹', USD: '$', EUR: '€', GBP: '£' }
/** Amounts arrive as whole paise or cents. */
export function money(v: number, cur: string): string {
  const s = (Math.abs(v) / 100).toLocaleString(cur === 'INR' ? 'en-IN' : 'en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return (v < 0 ? '−' : '') + (SYMBOL[cur] ?? (cur ? cur + ' ' : '')) + s
}
export function niceDay(d: string | null): string {
  return d ? new Date(d + 'T00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : ''
}
export const plural = (n: number, w: string) => `${n.toLocaleString()} ${w}${n === 1 ? '' : 's'}`
const SMALL = new Set(['AND', 'OF', 'THE'])
export const titled = (s: string) => s.split(' ').map((w, i) => (i && SMALL.has(w) ? w.toLowerCase() : w.charAt(0) + w.slice(1).toLowerCase())).join(' ')

export const size = (n: number) => (n < 1e6 ? `${Math.max(1, Math.round(n / 1e3))} KB` : `${(n / 1e6).toFixed(1)} MB`)
export function ago(t: number): string {
  const s = Date.now() / 1000 - t
  if (s < 60) return 'Just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  if (s < 172800) return 'Yesterday'
  return new Date(t * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

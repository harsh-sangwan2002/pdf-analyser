import { useEffect, useRef, useState } from 'react'
import { api, money, niceDay, plural, titled, toQuery, type Doc, type Filters, type Person, type Summary, type Tx } from './api'
import { Icon } from './Icon'

const PAGE = 100

export function StatementView({ doc, filters, setFilters, tab, setTab, selected, onSelect, onRows }: {
  doc: Doc; filters: Filters; setFilters: (f: Filters) => void; tab: 'transactions' | 'people'; setTab: (t: 'transactions' | 'people') => void
  selected: number | null; onSelect: (t: Tx) => void; onRows: (r: Tx[]) => void
}) {
  const s = doc.meta!.statement!
  const [rows, setRows] = useState<Tx[]>([])
  const [sum, setSum] = useState<Summary | null>(null)
  const [people, setPeople] = useState<Person[] | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const q = toQuery(filters)
  const seq = useRef(0)

  useEffect(() => {
    const ac = new AbortController()
    seq.current++
    setError('')
    api<{ rows: Tx[]; summary: Summary }>(`/documents/${doc.id}/transactions?limit=${PAGE}&${q}`, { signal: ac.signal })
      .then(r => { setRows(r.rows); setSum(r.summary); onRows(r.rows) }, e => e.name !== 'AbortError' && setError(e.message))
    return () => ac.abort()
  }, [doc.id, q, onRows])

  useEffect(() => {
    if (tab !== 'people') return
    const ac = new AbortController()
    api<Person[]>(`/documents/${doc.id}/people?${q}`, { signal: ac.signal }).then(setPeople, e => e.name !== 'AbortError' && setError(e.message))
    return () => ac.abort()
  }, [doc.id, q, tab])

  const more = async () => {
    const mine = seq.current
    setLoading(true)
    try {
      const r = await api<{ rows: Tx[] }>(`/documents/${doc.id}/transactions?limit=${PAGE}&offset=${rows.length}&${q}`)
      if (mine === seq.current) { const all = [...rows, ...r.rows]; setRows(all); onRows(all) }
    } catch (e) { setError((e as Error).message) } finally { setLoading(false) }
  }

  const cur = s.currency
  const m = (v: number | null) => (v === null ? '–' : money(v, cur))
  const filtered = Object.keys(filters).some(k => k !== 'sort')
  const unchecked = s.count - s.verified - s.mismatched

  return (
    <section className="statement">
      <dl className="totals">
        {!filtered && <div className="card"><dt>Opening balance</dt><dd>{m(s.opening)}</dd></div>}
        <div className="card"><dt>Money in</dt><dd className="in">{sum ? m(sum.sum_in) : '–'}</dd><small>{sum && plural(sum.n_in, 'credit')}</small></div>
        <div className="card"><dt>Money out</dt><dd>{sum ? m(sum.sum_out) : '–'}</dd><small>{sum && plural(sum.n_out, 'debit')}</small></div>
        {!filtered && <div className="card"><dt>Closing balance</dt><dd>{m(s.closing)}</dd></div>}
      </dl>
      <p className={'trust' + (s.mismatched ? ' warned' : '')}><Icon name={s.mismatched || s.verified <= unchecked ? 'alert' : 'check'} /><span>
        {s.mismatched > 0
          ? <><b>{plural(s.mismatched, 'row')} {s.mismatched === 1 ? 'does' : 'do'} not agree with the printed running balance.</b> Check {s.mismatched === 1 ? 'it' : 'them'} against the PDF. <button className="link" onClick={() => { setTab('transactions'); setFilters({ unverified: true }) }}>Show {s.mismatched === 1 ? 'it' : 'them'}</button></>
          : s.verified > unchecked ? <>Every row agrees with the statement’s running balance{unchecked === 1 ? ', apart from the first, which has no earlier balance to compare with' : unchecked ? `, apart from ${unchecked.toLocaleString()} that have no balance to compare with` : ''}.</>
            : <>This statement does not print a balance after each row, so these figures could not be cross-checked.</>}
        {sum && sum.n_unknown > 0 && <> <b>{plural(sum.n_unknown, 'row')} could not be identified as credit or debit</b> and {sum.n_unknown === 1 ? 'is' : 'are'} left out of the totals.</>}
      </span></p>

      <FilterBar f={filters} set={setFilters} />

      <div className="subtabs">
        <div role="group" aria-label="Show">
          <button aria-pressed={tab === 'transactions'} onClick={() => setTab('transactions')}>Transactions{sum && <span> {sum.n.toLocaleString()}</span>}</button>
          <button aria-pressed={tab === 'people'} onClick={() => setTab('people')}>People</button>
        </div>
        <a className="btn small" href={`/api/documents/${doc.id}/transactions.csv?${q}`} download><Icon name="download" />CSV</a>
      </div>
      {error && <p className="alert" role="alert">{error}</p>}

      {tab === 'transactions' ? <>
        {rows.length > 0 && <div className="card table"><table className="tx">
          <thead><tr><th>Date</th><th>Details</th><th className="num">Money out</th><th className="num">Money in</th><th className="num bal">Balance</th></tr></thead>
          <tbody>{rows.map(r => (
            <tr key={r.id} className={(selected === r.id ? 'on ' : '') + (r.verified === 0 ? 'flag' : '')} onClick={() => onSelect(r)}>
              <td className="day">{niceDay(r.day)}</td>
              <td className="det"><button className="rowlink" title={`Show on page ${r.page}`}>{r.party ? titled(r.party) : r.descr.slice(0, 60)}</button><small>{r.descr}</small>
                {r.verified === 0 && <small className="bad">Does not agree with the running balance</small>}</td>
              <td className={'num out' + (r.credit === 1 ? ' none' : '')}>{r.credit === 0 && m(r.amount)}{r.credit === null && <span className="bad" title="Credit or debit is unclear">{m(r.amount)}?</span>}</td>
              <td className={'num in' + (r.credit === 1 ? '' : ' none')}>{r.credit === 1 && <><span className="sign">+</span>{m(r.amount)}</>}</td>
              <td className="num bal">{m(r.balance)}</td>
            </tr>))}</tbody>
        </table></div>}
        {sum?.n === 0 && <p className="empty">No transactions match. <button className="link" onClick={() => setFilters({})}>Show all {s.count.toLocaleString()}</button></p>}
        {sum && rows.length < sum.n && rows.length > 0 && <button className="btn" disabled={loading} onClick={more}>{loading ? 'Loading…' : `Show more (${(sum.n - rows.length).toLocaleString()} left)`}</button>}
      </> : people?.length === 0 ? <p className="empty">No names were found in these transactions.</p> : <div className="card table"><table className="tx people">
        <thead><tr><th>Name</th><th className="num">Times</th><th className="num">Money out</th><th className="num">Money in</th></tr></thead>
        <tbody>{people?.map(p => (
          <tr key={p.party} onClick={() => { setTab('transactions'); setFilters({ ...filters, who: undefined, party: p.party }) }}>
            <td><button className="rowlink">{titled(p.party)}</button></td><td className="num">{p.n}</td>
            <td className="num">{p.sum_out > 0 && m(p.sum_out)}</td><td className="num in">{p.sum_in > 0 && m(p.sum_in)}</td>
          </tr>))}</tbody>
      </table></div>}
    </section>
  )
}

type Draft = { who: string; from: string; to: string; min: string; max: string }
const drafted = (f: Filters): Draft => ({
  who: f.party ? titled(f.party) : (f.who ?? []).join(' or '), from: f.date_from ?? '', to: f.date_to ?? '',
  min: f.min !== undefined ? String(f.min / 100) : '', max: f.max !== undefined ? String(f.max / 100) : '',
})
/** "1,000", "₹500" and "2.50" are all amounts. */
const amount = (v: string) => { const n = parseFloat(v.replace(/[^\d.]/g, '')); return isNaN(n) ? undefined : Math.round(n * 100) }

function FilterBar({ f, set }: { f: Filters; set: (f: Filters) => void }) {
  const [d, setD] = useState(() => drafted(f))
  const [open, setOpen] = useState(false)
  const now = JSON.stringify(drafted(f))
  const own = useRef('')
  // filters can also change from outside, for example from an answer. Our own changes must not rewrite what is being typed.
  useEffect(() => { if (now !== own.current) setD(JSON.parse(now)); own.current = '' }, [now])
  const tidy = (o: Filters) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== '' && v !== false && !(Array.isArray(v) && !v.length))) as Filters
  const clean = (o: Filters) => set(tidy(o))
  const apply = () => {
    if (JSON.stringify(d) === now) return
    const same = d.who.trim() === drafted(f).who
    const next = tidy({ ...f, ...(same ? {} : { party: undefined, who: d.who.split(/\s+or\s+|,/i).map(x => x.trim()).filter(Boolean) }),
      date_from: d.from, date_to: d.to, min: amount(d.min), max: amount(d.max) })
    const after = JSON.stringify(drafted(next))
    if (after === now) return
    own.current = after
    set(next)
  }
  // applied shortly after typing stops; a year still being typed ("0002") is not a date yet
  useEffect(() => {
    if ([d.from, d.to].some(x => x && x < '1900')) return
    const t = setTimeout(apply, 350)
    return () => clearTimeout(t)
  }, [d]) // eslint-disable-line react-hooks/exhaustive-deps
  const field = (k: keyof Draft) => ({ value: d[k], onChange: (e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, [k]: e.target.value }), onBlur: apply,
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter') { e.preventDefault(); apply() } } })
  const active = Object.keys(f).filter(k => k !== 'sort').length
  return (
    <div className={'filters card' + (open ? ' open' : '')}>
      <label className="searchbox"><Icon name="search" /><input type="search" {...field('who')} placeholder="Name or words" aria-label="Name or words" /></label>
      <div className="seg" role="group" aria-label="Direction">
        {([[undefined, 'All'], ['in', 'In'], ['out', 'Out']] as const).map(([v, l]) =>
          <button key={l} aria-pressed={f.direction === v} onClick={() => clean({ ...f, direction: v })}>{l}</button>)}
      </div>
      <button className="btn small togglefilters" aria-expanded={open} onClick={() => setOpen(!open)}><Icon name="filter" />Filters{active > 0 && <span className="count">{active}</span>}</button>
      <div className="extra">
        <label className="field">From<input type="date" {...field('from')} /></label>
        <label className="field">To<input type="date" {...field('to')} /></label>
        <label className="field">At least<input inputMode="decimal" placeholder="0" {...field('min')} /></label>
        <label className="field">At most<input inputMode="decimal" placeholder="Any" {...field('max')} /></label>
        <label className="field">Sort by<select value={f.sort ?? 'doc'} onChange={e => clean({ ...f, sort: e.target.value === 'doc' ? undefined : e.target.value })}>
          <option value="doc">As printed</option><option value="newest">Newest</option><option value="oldest">Oldest</option><option value="largest">Largest</option><option value="smallest">Smallest</option>
        </select></label>
        {active > 0 && <button className="link" onClick={() => set({})}>Clear filters</button>}
      </div>
    </div>
  )
}

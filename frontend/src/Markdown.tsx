import type { ReactNode } from 'react'

/** The small part of Markdown that answers use. Builds elements, never HTML strings. */
export function Markdown({ text, onPage }: { text: string; onPage: (p: number) => void }) {
  const inline = (s: string): ReactNode[] =>
    s.split(/(\*\*[^*]+\*\*|`[^`]+`|\[pp?\. ?\d+[^\]]*\])/g).map((t, i) => {
      if (t.startsWith('**')) return <strong key={i}>{t.slice(2, -2)}</strong>
      if (t.startsWith('`')) return <code key={i}>{t.slice(1, -1)}</code>
      if (/^\[pp?\./.test(t)) return <span key={i}>{(t.match(/\d+/g) ?? []).map((n, j) => <button key={j} className="cite" onClick={() => onPage(+n)}>Page {n}</button>)}</span>
      return t
    })
  const cells = (l: string) => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim())
  const out: ReactNode[] = []
  const lines = text.split('\n')
  for (let i = 0; i < lines.length;) {
    const l = lines[i]
    if (!l.trim()) { i++; continue }
    if (/^\s*\|/.test(l) && /^\s*\|?[\s:|-]+$/.test(lines[i + 1] ?? '')) {
      const head = cells(l), rows: string[][] = []
      for (i += 2; i < lines.length && /^\s*\|/.test(lines[i]); i++) rows.push(cells(lines[i]))
      out.push(<div className="scroll" key={i}><table><thead><tr>{head.map((c, j) => <th key={j}>{inline(c)}</th>)}</tr></thead>
        <tbody>{rows.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{inline(c)}</td>)}</tr>)}</tbody></table></div>)
      continue
    }
    const item = /^\s*(?:[-*]|\d+[.)])\s+/
    if (item.test(l)) {
      const items: string[] = [], ordered = /^\s*\d/.test(l)
      for (; i < lines.length && item.test(lines[i]); i++) items.push(lines[i].replace(item, ''))
      const li = items.map((t, j) => <li key={j}>{inline(t)}</li>)
      out.push(ordered ? <ol key={i}>{li}</ol> : <ul key={i}>{li}</ul>)
      continue
    }
    if (/^#+\s/.test(l)) { out.push(<h4 key={i}>{inline(l.replace(/^#+\s/, ''))}</h4>); i++; continue }
    const para = [l]
    for (i++; i < lines.length && lines[i].trim() && !item.test(lines[i]) && !/^\s*[|#]/.test(lines[i]); i++) para.push(lines[i])
    out.push(<p key={i}>{inline(para.join(' '))}</p>)
  }
  return <div className="md">{out}</div>
}

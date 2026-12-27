import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './Icon'

type Recognition = {
  lang: string; interimResults: boolean; continuous: boolean
  start(): void; stop(): void; abort(): void
  onresult: ((e: any) => void) | null; onerror: ((e: any) => void) | null; onend: (() => void) | null
}
const Speech: (new () => Recognition) | undefined = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition

const VOICE_ERRORS: Record<string, string> = {
  'not-allowed': 'Microphone access is blocked. Allow it in your browser’s site settings, then try again.',
  'service-not-allowed': 'Voice input is turned off in this browser.',
  'audio-capture': 'No microphone was found.',
  network: 'Voice input needs an internet connection.',
  'no-speech': 'Nothing was heard. Try again a little closer to the microphone.',
}

export function AskBox({ busy, onAsk, onStop }: { busy: boolean; onAsk: (q: string) => void; onStop: () => void }) {
  const [text, setText] = useState('')
  const [listening, setListening] = useState(false)
  const [note, setNote] = useState('')
  const rec = useRef<Recognition | null>(null)
  const box = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === '/' && !e.metaKey && !e.ctrlKey && !(e.target as HTMLElement).closest('input,textarea,select,dialog')) { e.preventDefault(); box.current?.focus() }
    }
    window.addEventListener('keydown', key)
    return () => { window.removeEventListener('keydown', key); if (rec.current) { rec.current.onend = null; rec.current.abort() } }
  }, [])
  useLayoutEffect(() => { const b = box.current!; b.style.height = 'auto'; b.style.height = Math.min(b.scrollHeight, 160) + 'px' }, [text])

  const submit = (q: string) => {
    q = q.trim()
    if (!q || busy) return
    setNote(''); onAsk(q); setText('')
  }

  const listen = () => {
    if (listening) return rec.current?.stop()
    const r = (rec.current = new Speech!())
    r.lang = navigator.language || 'en-US'
    r.interimResults = true
    r.continuous = false
    let heard = '', failed = false
    r.onresult = e => { heard = [...e.results].map((x: any) => x[0].transcript).join(''); setText(heard) }
    r.onerror = e => { failed = true; if (e.error !== 'aborted') setNote(VOICE_ERRORS[e.error] ?? 'Voice input stopped working. Try again.') }
    r.onend = () => { setListening(false); if (heard && !failed) submit(heard) }
    setNote(''); setText('')
    try { r.start(); setListening(true) } catch { setNote('Voice input could not start. Try again.') }
  }

  return (
    <form className="ask" onSubmit={e => { e.preventDefault(); submit(text) }}>
      <div className={'askbox' + (listening ? ' listening' : '')}>
        <textarea ref={box} rows={1} value={text} onChange={e => setText(e.target.value)} placeholder={listening ? 'Listening…' : 'Ask about this document'}
          onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(text) } }}
          aria-label="Ask about this document" maxLength={2000} enterKeyHint="send" autoFocus={matchMedia('(hover: hover)').matches} />
        {Speech && <button type="button" className="iconbtn mic" onClick={listen} aria-pressed={listening} aria-label={listening ? 'Stop listening' : 'Ask by voice'} title={listening ? 'Stop listening' : 'Ask by voice'}><Icon name="mic" size={20} /></button>}
        {busy ? <button type="button" className="sendbtn" onClick={onStop} aria-label="Stop" title="Stop"><Icon name="stop" /></button>
          : <button className="sendbtn" disabled={!text.trim()} aria-label="Send" title="Send"><Icon name="send" /></button>}
      </div>
      {note && <p className="hint" role="status">{note}</p>}
    </form>
  )
}

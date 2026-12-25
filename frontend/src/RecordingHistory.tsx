import { useEffect, useRef, useState } from 'react'
import { api, ApiError, recordingUrl } from './api'
import type { Recording, Recordings, Session } from './api'
import { formatBytes } from './ManualRecording'

function localDay(seconds: number) {
  const date = new Date(seconds * 1000)
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}
const unfinished = (item: Recording) => ['starting', 'recording', 'finalizing'].includes(item.state)

function DeleteDialog({ busy, error, onCancel, onConfirm }: { busy: boolean; error: string; onCancel: () => void; onConfirm: () => void }) {
  const root = useRef<HTMLDivElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    const containFocus = (event: FocusEvent) => {
      if (root.current && !root.current.contains(event.target as Node)) root.current.focus()
    }
    document.addEventListener('focusin', containFocus)
    cancel.current?.focus()
    return () => {
      document.removeEventListener('focusin', containFocus)
      if (previous?.isConnected) previous.focus()
    }
  }, [])
  useEffect(() => { if (busy) root.current?.focus() }, [busy])
  return <div className="modal-backdrop"><div ref={root} role="dialog" aria-modal="true" aria-labelledby="delete-recording-title" aria-describedby="delete-recording-description" className="card recording-dialog" tabIndex={-1} onKeyDown={event => {
    if (event.key === 'Escape') { event.preventDefault(); if (!busy) onCancel() }
    if (event.key === 'Tab') {
      const buttons = Array.from(root.current!.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'))
      event.preventDefault()
      if (!buttons.length) root.current?.focus()
      else {
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
        buttons[index < 0 ? (event.shiftKey ? buttons.length - 1 : 0) : (index + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length].focus()
      }
    }
  }}>
    <h2 id="delete-recording-title">Delete this recording?</h2>
    <p id="delete-recording-description">This permanently removes the selected recording from server storage. This cannot be undone.</p>
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="internet-actions"><button ref={cancel} disabled={busy} onClick={onCancel}>Cancel</button><button disabled={busy || !!error} onClick={onConfirm}>{busy ? 'Deleting…' : 'Delete permanently'}</button></div>
  </div></div>
}

function formatDuration(seconds: number) {
  const total = Math.max(0, Math.round(seconds))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

// A frame from the clip itself, loaded only once the tile scrolls into view.
function Thumbnail({ id }: { id: string }) {
  const box = useRef<HTMLSpanElement>(null)
  const [visible, setVisible] = useState(typeof IntersectionObserver === 'undefined')
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    if (visible || !box.current) return
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) setVisible(true) }, { rootMargin: '200px' })
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [visible])
  return <span ref={box} className="thumb-frame" aria-hidden="true">
    {visible && !failed && <video src={`${recordingUrl(id, 'media')}#t=0.5`} muted playsInline preload="metadata" tabIndex={-1} onError={() => setFailed(true)} />}
  </span>
}

// iPhone Safari plays with sound only when play() runs inside the tap itself.
function startPlayback(video: HTMLVideoElement | null) {
  if (!video) return
  try { void video.play()?.catch(() => {}) } catch { /* the controls stay available */ }
}
// The open clip moves to its own row; keep it on screen.
function revealTile(tile: HTMLLIElement | null) {
  tile?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
}

const problems: Partial<Record<Recording['state'], string>> = {
  starting: 'Recording now…', recording: 'Recording now…', finalizing: 'Saving…',
  interrupted: 'This clip was cut off and cannot be played.', failed: 'This clip could not be saved.',
}

export default function RecordingHistory({ data, loading, error, onRefresh, session, onExpired }: {
  data?: Recordings; loading: boolean; error?: string; onRefresh: () => void; session: Session; onExpired: () => void
}) {
  const [date, setDate] = useState('')
  const [reason, setReason] = useState('all')
  const [playing, setPlaying] = useState<string>()
  const [mediaError, setMediaError] = useState('')
  const [deleting, setDeleting] = useState<Recording>()
  const [busy, setBusy] = useState(false)
  const [deleteError, setDeleteError] = useState('')
  const [notice, setNotice] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => { request.current?.abort() }, [])
  // New clips appear by themselves. Never refresh under a playing video or an open question.
  const paused = !!playing || !!deleting || loading
  const refresh = useRef(onRefresh)
  refresh.current = onRefresh
  useEffect(() => {
    if (paused) return
    const timer = setInterval(() => { if (!document.hidden && navigator.onLine !== false) refresh.current() }, 10000)
    return () => clearInterval(timer)
  }, [paused])
  const items = data?.items.filter(item => (!date || localDay(item.started_at) === date) && (reason === 'all' || item.reason === reason)) ?? []
  const selected = !error ? items.find(item => item.id === playing && item.state === 'ready') : undefined
  async function remove() {
    if (!deleting || unfinished(deleting) || request.current || error) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setDeleteError(''); setNotice('')
    try {
      await api.deleteRecording(deleting.id, true, session.csrf_token, controller.signal)
      if (controller.signal.aborted) return
      setPlaying(undefined); setDeleting(undefined)
      setNotice('Recording deleted.')
      onRefresh()
    } catch (e) {
      if (controller.signal.aborted) return
      setDeleteError(`${e instanceof ApiError ? e.message : 'Deletion failed.'} Deletion is not confirmed. Cancel and check the list before trying again.`)
      if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) onExpired()
    } finally {
      if (!controller.signal.aborted) { request.current = null; setBusy(false) }
    }
  }
  return <section className="card recording-history" aria-labelledby="recording-history-heading">
    <div className="recording-header"><h2 id="recording-history-heading">Recordings</h2>
    <div className="recording-filters">
      <label><span className="filter-label">Show</span><select value={reason} onChange={event => { setReason(event.target.value); setPlaying(undefined) }}><option value="all">All clips</option><option value="motion">Motion</option><option value="manual">Manual</option></select></label>
      <label>Date<input type="date" value={date} onChange={event => { setDate(event.target.value); setPlaying(undefined) }} /></label>
    </div></div>
    {notice && <p role="status" className="info-message">{notice}</p>}
    {!data || !items.length ? <div className="empty-state"><h3>{!data ? loading ? 'Loading recordings…' : 'Recordings unavailable' : data.items.length ? 'No recordings match' : 'No recordings yet'}</h3>
      {data && <p>{data.items.length ? 'Choose another date or show all clips.' : 'Clips appear here by themselves after motion or a manual recording.'}</p>}</div> : <ul className="recording-gallery">{items.map(item => {
      const open = selected?.id === item.id
      const when = new Date(item.started_at * 1000)
      return <li key={item.id} ref={open ? revealTile : undefined} className={open ? 'recording-tile open' : 'recording-tile'}>
        {open ? <div className="recording-playback"><video ref={startPlayback} src={recordingUrl(item.id, 'media')} controls autoPlay playsInline preload="metadata" aria-label="Recorded video" onError={() => setMediaError('This recording cannot be played right now.')} />
          {mediaError && <p role="alert" className="error-message">{mediaError}</p>}</div>
          : item.state === 'ready' ? <button className="recording-thumb" aria-label="Play recording" disabled={!!error || busy} onClick={() => { setMediaError(''); setPlaying(item.id) }}>
            <Thumbnail id={item.id} />
            <span className="thumb-play" aria-hidden="true"><svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z" /></svg></span>
            {item.duration_seconds !== null && <span className="thumb-duration" aria-hidden="true">{formatDuration(item.duration_seconds)}</span>}
          </button>
          : <div className="recording-thumb thumb-pending"><span>{problems[item.state]}</span></div>}
        <div className="recording-meta">
          <div className="recording-title"><span className={`reason-tag reason-${item.reason}`}>{item.reason === 'motion' ? 'Motion' : 'Manual'}</span>
            <time dateTime={when.toISOString()} title={when.toLocaleString()}>{when.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</time></div>
          {item.state === 'ready' && <p className="fine">{`${item.duration_seconds === null ? 'Unknown length' : `${Math.round(item.duration_seconds)} sec`} · ${formatBytes(item.size_bytes)}`}</p>}
          <div className="recording-actions">
            {open && <button aria-label="Close recording" onClick={() => setPlaying(undefined)}>Close</button>}
            {item.state === 'ready' && <a className="recording-download" aria-label="Download recording" href={recordingUrl(item.id, 'download')} download>Download</a>}
            {!unfinished(item) && <button aria-label="Delete recording" disabled={!!error || busy} onClick={() => { setDeleteError(''); setNotice(''); setDeleting(item) }}>Delete</button>}
          </div>
        </div>
      </li>
    })}</ul>}
    {deleting && <DeleteDialog busy={busy} error={deleteError} onCancel={() => { if (!busy) setDeleting(undefined) }} onConfirm={() => { if (!deleteError) void remove() }} />}
  </section>
}

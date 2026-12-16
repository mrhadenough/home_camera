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

export default function RecordingHistory({ data, loading, error, onRefresh, session, onExpired }: {
  data?: Recordings; loading: boolean; error?: string; onRefresh: () => void; session: Session; onExpired: () => void
}) {
  const [date, setDate] = useState('')
  const [state, setState] = useState('all')
  const [playing, setPlaying] = useState<string>()
  const [mediaError, setMediaError] = useState('')
  const [deleting, setDeleting] = useState<Recording>()
  const [busy, setBusy] = useState(false)
  const [deleteError, setDeleteError] = useState('')
  const [notice, setNotice] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => { request.current?.abort() }, [])
  const items = data?.items.filter(item => (!date || localDay(item.started_at) === date) && (state === 'all' || item.state === state)) ?? []
  const selected = !loading && !error ? items.find(item => item.id === playing && item.state === 'ready') : undefined
  async function remove() {
    if (!deleting || unfinished(deleting) || request.current || loading || error) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setDeleteError(''); setNotice('')
    try {
      await api.deleteRecording(deleting.id, true, session.csrf_token, controller.signal)
      if (controller.signal.aborted) return
      setPlaying(undefined); setDeleting(undefined)
      setNotice('Server accepted deletion. Refreshing the library to verify its contents.')
      onRefresh()
    } catch (e) {
      if (controller.signal.aborted) return
      setDeleteError(`${e instanceof ApiError ? e.message : 'Deletion failed.'} Deletion is not confirmed. Cancel and refresh the library before trying again.`)
      if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) onExpired()
    } finally {
      if (!controller.signal.aborted) { request.current = null; setBusy(false) }
    }
  }
  return <section className="card recording-history" aria-labelledby="recording-history-heading">
    <div className="card-heading"><h2 id="recording-history-heading">Recordings</h2><span className="subtle-label">{data ? 'SOURCE: SERVER' : 'SOURCE: UNAVAILABLE'}</span></div>
    <p className="fine">Server recordings may be manual or opt-in motion clips. History does not indicate whether motion recording is currently armed. Playback and downloads require your authenticated session. Times and date filters use your local timezone.</p>
    <div className="recording-filters"><label>Recording date<input type="date" value={date} onChange={event => { setDate(event.target.value); setPlaying(undefined) }} /></label>
      <label>Recording state<select value={state} onChange={event => { setState(event.target.value); setPlaying(undefined) }}><option value="all">All states</option>{['starting', 'recording', 'finalizing', 'ready', 'interrupted', 'failed'].map(value => <option key={value} value={value}>{value}</option>)}</select></label>
      <button disabled={loading || busy} onClick={() => { setPlaying(undefined); onRefresh() }}>Refresh recordings</button>
    </div>
    {notice && <p role="status" className="info-message">{notice}</p>}
    {!data || !items.length ? <div className="empty-state"><h3>{loading ? 'Loading recordings…' : !data ? 'Recordings unavailable' : data.items.length ? 'No recordings match these filters' : 'No recordings yet'}</h3><p>{!data ? 'No recording history can be confirmed until the server responds.' : 'The server library contains no matching recordings. Use the manual recording controls on Live view.'}</p></div> : <ul className="recording-list">{items.map(item => <li key={item.id}>
      <div><strong>{item.reason === 'motion' ? 'Motion' : 'Manual'} · {item.state}</strong><p><time dateTime={new Date(item.started_at * 1000).toISOString()}>{new Date(item.started_at * 1000).toLocaleString()}</time></p>
        <p className="fine">Duration: {item.duration_seconds === null ? 'Unknown' : `${item.duration_seconds.toFixed(1)} seconds`} · Size: {formatBytes(item.size_bytes)} · Source: server · Reason: {item.reason}</p>
        <p className="fine">Ended: {item.ended_at === null ? 'Not confirmed' : new Date(item.ended_at * 1000).toLocaleString()}</p>
        {item.error && <p className="error-message">The server reported a recording problem. Details are not displayed.</p>}
      </div>
      <div className="internet-actions">
        <button disabled={loading || !!error || busy || item.state !== 'ready'} onClick={() => { setMediaError(''); setPlaying(item.id) }}>Play recording</button>
        {!loading && !error && !busy && item.state === 'ready' ? <a className="recording-download" href={recordingUrl(item.id, 'download')} download>Download recording</a> : <button disabled>Download recording</button>}
        <button disabled={loading || !!error || busy || unfinished(item)} onClick={() => { setDeleteError(''); setDeleting(item) }}>Delete recording</button>
      </div>
      {unfinished(item) && <p className="fine">Recording is unfinished. Playback, download and deletion are unavailable until the server finishes.</p>}
      {item.state !== 'ready' && !unfinished(item) && <p className="fine">Media unavailable for this recording state.</p>}
    </li>)}</ul>}
    {selected && <div className="recording-playback"><video key={selected.id} src={recordingUrl(selected.id, 'media')} controls playsInline preload="metadata" aria-label="Recorded video with audio controls" onError={() => setMediaError('Recording playback is unavailable. Check your session and refresh the library.')} />
      <p className="fine">Native controls include audio where the recording has an audio track.</p><button onClick={() => setPlaying(undefined)}>Close playback</button>{mediaError && <p role="alert" className="error-message">{mediaError}</p>}
    </div>}
    {deleting && <DeleteDialog busy={busy} error={deleteError} onCancel={() => { if (!busy) setDeleting(undefined) }} onConfirm={() => { if (!deleteError) void remove() }} />}
  </section>
}

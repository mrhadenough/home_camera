import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { RecordingStatus, Session } from './api'

export function formatBytes(value: number) {
  if (value < 1024) return `${value} B`
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KiB`
  return `${(value / 1024 ** 2).toFixed(1)} MiB`
}

function useRecordingStatus(session: Session, onExpired: () => void) {
  const [status, setStatus] = useState<RecordingStatus>()
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const active = useRef<AbortController | null>(null)
  const perform = useCallback(async (action?: 'start' | 'stop') => {
    if (active.current) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true); setError('')
    try {
      const next = action ? await api.setRecording(action, session.csrf_token, controller.signal) : await api.recording(controller.signal)
      if (!controller.signal.aborted) setStatus(next)
    } catch (e) {
      if (controller.signal.aborted) return
      setStatus(undefined)
      setError(`${e instanceof ApiError ? e.message : 'Recording request failed.'} Recording state is unknown. Refresh status before issuing another command; commands are never retried automatically.`)
      if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) onExpired()
    } finally {
      if (!controller.signal.aborted) { active.current = null; setBusy(false) }
    }
  }, [session.csrf_token, session.auth_disabled, onExpired])
  useEffect(() => {
    void perform()
    return () => { active.current?.abort(); active.current = null }
  }, [perform])
  return { status, busy, error, perform }
}

const labels: Record<RecordingStatus['state'], string> = {
  disabled: 'Disabled — enable server recording in Settings', idle: 'Idle — no recording in progress',
  starting: 'Starting — waiting for the server', recording: 'Recording — server reported',
  finalizing: 'Finalizing — media is not ready yet', unavailable: 'Unavailable — recorder or camera offline',
}

export default function ManualRecording({ session, onExpired }: { session: Session; onExpired: () => void }) {
  const { status, busy, error, perform } = useRecordingStatus(session, onExpired)
  const canStart = status?.configured && status.available && status.storage.configured && status.state === 'idle' && status.active === null
  const canStop = status?.configured && status.active && ['starting', 'recording'].includes(status.state) && status.active.state === status.state
  return <section className="card manual-recording" aria-labelledby="manual-recording-heading">
    <div className="card-heading"><h2 id="manual-recording-heading">Manual server recording</h2><span className="subtle-label">SOURCE: SERVER</span></div>
    <p aria-live="polite">{busy ? 'Checking recording state…' : status ? labels[status.state] : 'Unknown — recording state unavailable'}</p>
    {status?.active && <p className="fine">Active {status.active.reason} recording: {status.active.state} · Started {new Date(status.active.started_at * 1000).toLocaleString()}. {status.active.error ? 'The server reported a recording problem.' : ''}</p>}
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="internet-actions">
      <button className="primary" disabled={busy || !canStart} aria-describedby="recording-reason" onClick={() => { if (canStart) void perform('start') }}>Start recording</button>
      <button disabled={busy || !canStop} onClick={() => { if (canStop) void perform('stop') }}>Stop recording</button>
      <button disabled={busy} onClick={() => { void perform() }}>Refresh recording status</button>
    </div>
    <details className="control-details"><summary>Recording details</summary>
      <p id="recording-reason" className="fine">{status && !status.configured ? 'Server recording and storage are not configured. ' : ''}Server-enforced maximum: {status ? `${status.max_duration_seconds} seconds (${(status.max_duration_seconds / 60).toLocaleString()} minutes)` : '5 minutes (300 seconds); current limit unverified'}. Enable automatic motion clips separately in Settings. Motion recording is independent of PTZ and person detection.</p>
    <p className="fine">Records video and available camera audio. Muting the live player does not mute saved clips.</p>
    <p className="fine">Status is checked on entry or manually. No periodic camera or recorder polling. Refresh to see finalization or the automatic time-limit stop. A request is not proof of captured footage; only ready history items can be played.</p>
    </details>
  </section>
}

export function RecordingStorage({ session, onExpired }: { session: Session; onExpired: () => void }) {
  const { status, busy, error, perform } = useRecordingStatus(session, onExpired)
  const storage = status?.storage
  return <section className="card" aria-labelledby="recording-storage-heading"><div className="card-heading"><h2 id="recording-storage-heading">Recording storage</h2></div>
    <dl className="diagnostics">{([
      ['Recorder state', status ? labels[status.state] : busy ? 'Loading…' : 'Unknown'],
      ['Recording storage configured', storage ? storage.configured ? 'Yes' : 'No' : 'Unknown'],
      ['Used space', storage ? formatBytes(storage.used_bytes) : 'Unknown'], ['Storage limit', storage ? formatBytes(storage.max_bytes) : 'Unknown'],
      ['Free disk space', storage?.free_bytes != null ? formatBytes(storage.free_bytes) : 'Unknown'],
      ['Minimum free space', storage ? formatBytes(storage.min_free_bytes) : 'Unknown'], ['Retention', storage ? `${storage.retention_days} days` : 'Unknown'],
      ['Maximum duration', status ? `${status.max_duration_seconds} seconds` : 'Unknown'],
    ] as const).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    {error && <p role="alert" className="error-message">{error}</p>}
    <button disabled={busy} onClick={() => { void perform() }}>Refresh recording storage</button>
    <p className="fine">Server-reported storage only. Configured storage does not mean automatic recording is armed or that camera hardware is verified.</p>
  </section>
}

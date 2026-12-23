import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { CameraInternetAction, CameraInternetStatus, Session } from './api'

const unverified = 'Could not confirm whether the camera has internet access. Check again before relying on it.'

function statusLabel(status?: CameraInternetStatus) {
  if (!status) return 'Unknown'
  if (!status.configured || status.mode === 'not_configured') return 'Available after the camera is connected'
  if (status.mode === 'blocked' && status.access === 'blocked') return 'Blocked'
  if (status.access === 'allowed' && status.mode === 'persistent') return 'Allowed until you block it'
  if (status.access === 'allowed' && status.mode === 'temporary') {
    if (status.restore_at === null || status.restore_at <= Date.now() / 1000) return 'Unknown — the time limit has passed'
    return 'Allowed for a limited time'
  }
  return 'Unknown'
}

export default function CameraInternet({ session, onExpired }: { session: Session; onExpired: (notice?: string) => void }) {
  const [status, setStatus] = useState<CameraInternetStatus>()
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [choice, setChoice] = useState('180')
  const [acknowledged, setAcknowledged] = useState(false)
  const mounted = useRef(false)
  const active = useRef<AbortController | null>(null)
  const polling = useRef(true)

  const perform = useCallback(async (action?: CameraInternetAction): Promise<void> => {
    if (!mounted.current || active.current) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setError('')
    if (action) setAcknowledged(false)
    try {
      const next = action
        ? await api.setCameraInternet(action, session.csrf_token, controller.signal)
        : await api.cameraInternet(controller.signal)
      if (controller.signal.aborted) return
      setStatus(next)
      polling.current = next.configured
      if (!(next.configured && next.mode === 'blocked' && next.access === 'blocked')) setAcknowledged(false)
    } catch (e) {
      if (controller.signal.aborted) return
      setStatus(previous => previous ? { ...previous, access: 'unknown', mode: 'unknown', restore_at: null } : undefined)
      setAcknowledged(false)
      if (e instanceof ApiError && e.status === 403) polling.current = false
      const detail = e instanceof Error ? e.message : 'Request failed.'
      setError(`${detail} ${unverified}`)
      if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) {
        polling.current = false
        onExpired(action ? `${session.auth_disabled ? 'Your session has ended or changed. Reconnect before trying again.' : 'Your session has ended. Please sign in again.'} ${unverified}` : undefined)
      }
    } finally {
      if (!controller.signal.aborted && mounted.current) {
        active.current = null
        setBusy(false)
      }
    }
  }, [session.csrf_token, session.auth_disabled, onExpired])

  useEffect(() => {
    mounted.current = true
    polling.current = true
    function refresh() {
      if (polling.current && !document.hidden && navigator.onLine !== false) void perform()
    }
    const timer = setInterval(refresh, 10000)
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('online', refresh)
    void perform()
    return () => {
      mounted.current = false
      clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('online', refresh)
      active.current?.abort()
      active.current = null
    }
  }, [perform])

  const canEnable = status?.configured && status.mode === 'blocked' && status.access === 'blocked'
  function enable() {
    if (busy || !canEnable || !acknowledged) return
    void perform(choice === 'persistent'
      ? { action: 'allow_persistent', confirm: true }
      : { action: 'allow_temporary', duration_seconds: Number(choice), confirm: true })
  }

  return <section className="card camera-internet" aria-labelledby="camera-internet-heading">
    <div className="card-heading"><h2 id="camera-internet-heading">Camera internet access</h2></div>
    <p className="muted">Video here works without it. While it is blocked, the Tapo app can show the camera as offline.</p>
    <p role="status"><strong>{busy && !status ? 'Checking…' : statusLabel(status)}</strong></p>
    {status && !error && status.access === 'unknown' && <p className="fine">{status.message}</p>}
    {status?.mode === 'temporary' && status.restore_at !== null && <p className="fine">Blocks again at {new Date(status.restore_at * 1000).toLocaleString()}.</p>}
    {error && <p className="error-message" role="alert">{error}</p>}
    {status?.configured && <>
      {canEnable && <fieldset disabled={busy}>
        <legend className="sr-only">Allow internet access</legend>
        <label className="internet-duration">Allow for<select value={choice} onChange={e => { setChoice(e.target.value); setAcknowledged(false) }}>
          <option value="180">3 minutes</option><option value="900">15 minutes</option><option value="3600">1 hour</option><option value="persistent">Until I block it</option>
        </select></label>
        <label className="internet-choice"><input type="checkbox" checked={acknowledged} onChange={e => setAcknowledged(e.target.checked)} />I understand the camera may send data to TP-Link while this is on.</label>
      </fieldset>}
      <div className="internet-actions">
        {canEnable ? <button className="primary" disabled={busy || !acknowledged} onClick={enable}>Allow internet</button>
          : <button className="primary" disabled={busy} onClick={() => { void perform({ action: 'block' }) }}>Block internet</button>}
      </div></>}
    {error && <button disabled={busy} onClick={() => { void perform() }}>Check again</button>}
  </section>
}

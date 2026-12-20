import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { CameraInternetAction, CameraInternetStatus, Session } from './api'

const unverified = 'Camera Internet state is not verified. Refresh status or inspect the router before assuming access is blocked or allowed.'

function statusLabel(status?: CameraInternetStatus) {
  if (!status) return 'Unknown — not verified'
  if (!status.configured || status.mode === 'not_configured') return 'Not configured — access unknown'
  if (status.mode === 'blocked' && status.access === 'blocked') return 'Blocked — verified by server'
  if (status.access === 'allowed' && status.mode === 'persistent') return 'Allowed — until manually blocked'
  if (status.access === 'allowed' && status.mode === 'temporary') {
    if (status.restore_at === null || status.restore_at <= Date.now() / 1000) return 'Unknown — temporary deadline requires verification'
    return 'Allowed — temporary'
  }
  return 'Unknown — not verified'
}

export default function CameraInternet({ session, onExpired }: { session: Session; onExpired: (notice?: string) => void }) {
  const [status, setStatus] = useState<CameraInternetStatus>()
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [mode, setMode] = useState<'temporary' | 'persistent'>('temporary')
  const [duration, setDuration] = useState(180)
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
    void perform(mode === 'temporary'
      ? { action: 'allow_temporary', duration_seconds: duration, confirm: true }
      : { action: 'allow_persistent', confirm: true })
  }

  return <section className="card camera-internet" aria-labelledby="camera-internet-heading">
    <div className="card-heading"><h2 id="camera-internet-heading">Camera Internet firewall</h2><span className="subtle-label">OPTIONAL ROUTER CONTROL</span></div>
    <p className="muted">When configured on the server, these controls make real router firewall changes, not camera/video commands. Router addresses and credentials are managed only on the server.</p>
    <p role="status">{busy ? 'Checking camera Internet state…' : statusLabel(status)}</p>
    {status && !error && <p className="fine">{status.message}</p>}
    {status?.mode === 'temporary' && status.restore_at !== null && <p className="fine">Scheduled block time (server): {new Date(status.restore_at * 1000).toLocaleString()}. A deadline is not proof that blocking succeeded.</p>}
    {error && <p className="error-message" role="alert">{error}</p>}
    <p className="info-message" id="internet-warning">Allowing Internet may let the camera send telemetry and queued uploads to external services. Persistent access stays enabled until you manually block it.</p>
    <p className="fine">Temporary windows close early on API restart or normal shutdown. The server monitors firewall health without an open browser and retries scheduled restoration after outages. Unknown or changed ACLs require review; monitoring never rewrites them. Persistent access survives API restarts.</p>
    <fieldset disabled={busy || !canEnable} aria-describedby="internet-warning internet-enable-reason">
      <legend>Choose Internet access</legend>
      <label className="internet-choice"><input type="radio" name="internet-mode" checked={mode === 'temporary'} onChange={() => { setMode('temporary'); setAcknowledged(false) }} />Temporary access</label>
      <label className="internet-duration">Temporary duration<select value={duration} disabled={busy || !canEnable || mode !== 'temporary'} onChange={e => { setDuration(Number(e.target.value)); setAcknowledged(false) }}>
        <option value={180}>3 minutes (180 seconds)</option><option value={900}>15 minutes (900 seconds)</option><option value={3600}>1 hour (3600 seconds)</option>
      </select></label>
      <label className="internet-choice"><input type="radio" name="internet-mode" checked={mode === 'persistent'} onChange={() => { setMode('persistent'); setAcknowledged(false) }} />Persistent — until manually blocked</label>
      <label className="internet-choice"><input type="checkbox" checked={acknowledged} onChange={e => setAcknowledged(e.target.checked)} />I acknowledge the telemetry and queued upload risk and want to enable Internet access.</label>
    </fieldset>
    <p className="fine" id="internet-enable-reason">Enabling requires server-verified blocked access and your explicit acknowledgement. Status refreshes automatically every 10 seconds while Settings is visible and online. Automatic checks never enable Internet access or replay your commands.</p>
    <div className="internet-actions">
      <button className="primary" disabled={busy || !canEnable || !acknowledged} onClick={enable}>Enable Internet access</button>
      <button disabled={busy || !status?.configured} onClick={() => { if (status?.configured) void perform({ action: 'block' }) }}>Block Internet now</button>
      <button disabled={busy} onClick={() => { void perform() }}>Refresh status</button>
    </div>
  </section>
}

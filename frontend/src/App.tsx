import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { api, ApiError } from './api'
import type { Camera, Session } from './api'
import CameraInternet from './CameraInternet'
import LiveCamera from './LiveCamera'
import RecordingHistory from './RecordingHistory'
import { RecordingStorage } from './ManualRecording'
import EventHistory, { subscriptionLabel } from './EventHistory'
import FeatureSettings from './FeatureSettings'
import ConnectionSettings from './ConnectionSettings'
import SetupChecklist from './SetupChecklist'

type Page = 'Live' | 'History' | 'Settings'

function Icon({ name, size = 22 }: { name: string; size?: number }) {
  const paths: Record<string, ReactNode> = {
    camera: <><rect x="3" y="6" width="13" height="12" rx="3" /><path d="m16 10 5-3v10l-5-3" /></>,
    Live: <><rect x="3" y="4" width="18" height="14" rx="3" /><path d="M8 22h8m-4-4v4m-2-14 5 3-5 3Z" /></>,
    History: <><path d="M3 11a9 9 0 1 1 2 7M3 4v7h7m2-4v5l3 2" /></>,
    Settings: <><circle cx="12" cy="12" r="3" /><path d="m9 3-1 3-3 1-2 4 2 2v4l4 2 3-1 3 1 4-2v-4l2-2-2-4-3-1-1-3Z" /></>,
    off: <><path d="m3 3 18 18M10 6h6v4l5-3v10l-5-3v2M6 6H5a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h11" /></>,
    lock: <><rect x="5" y="10" width="14" height="11" rx="3" /><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2" /></>,
    arrow: <path d="M5 12h14m-5-5 5 5-5 5" />,
  }
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name] ?? paths.camera}</svg>
}

function DemoNotice({ camera }: { camera?: Camera }) {
  const demo = camera?.mode === 'demo'
  const live = camera?.mode === 'live'
  return <aside className="demo-notice" aria-label={demo ? 'Demo mode notice' : 'Camera configuration notice'}>
    <span className="notice-icon"><Icon name="lock" /></span>
    <div><strong>{demo ? 'Demo mode · No camera connected' : live ? 'Live mode · Camera configured' : 'Camera setup required'}</strong><p>{demo ? 'Save camera connections in Settings, then recreate API and media to enable video and movement.' : 'Camera availability is reported by the server.'} Configured firewall controls in Settings can change router access.</p></div>
    <span className="badge">{demo ? 'DEMO' : live ? 'CONFIGURED' : 'CONSOLE'}</span>
  </aside>
}

function Login({ onLogin, notice }: { onLogin: (s: Session) => void; notice: string }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    setBusy(true); setError('')
    try { onLogin(await api.login(username, password)) }
    catch (e) { setError(e instanceof ApiError && e.status === 401 ? 'Sign-in failed. Check your username and password.' : errorMessage(e)) }
    finally { setPassword(''); setBusy(false) }
  }
  return <div className="login-layout">
    <main className="login-main" id="main"><Brand /><div className="login-card"><h2>Sign in to your console</h2><p className="muted">Use your server credentials.</p>
      {notice && <p role="status" className="info-message">{notice}</p>}
      <form onSubmit={submit} aria-label="Sign in">
        <label htmlFor="username">Username</label><input id="username" name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} required value={username} onChange={e => setUsername(e.target.value)} disabled={busy} />
        <label htmlFor="password">Password</label><input id="password" name="password" type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} disabled={busy} />
        {error && <p className="error-message" role="alert">{error}</p>}
        <button className="primary login-submit" disabled={busy} type="submit">{busy ? 'Signing in…' : 'Sign in'}<Icon name="arrow" size={18} /></button>
      </form>
      <p className="fine">Your password is never saved by this app.</p>
    </div><DemoNotice /></main>
  </div>
}

function Brand() { return <div className="brand"><Icon name="camera" size={20} /><span>Camera Console</span></div> }
function errorMessage(e: unknown) { return e instanceof Error ? e.message : 'Something went wrong. Please try again.' }

function useResource<T>(loader: (signal?: AbortSignal) => Promise<T>, expired: () => void, authDisabled = false) {
  const [state, setState] = useState<{ data?: T; error?: string; loading: boolean; retryable?: boolean }>({ loading: true })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setState(previous => ({ ...previous, error: undefined, loading: true }))
    loader(controller.signal).then(data => {
      if (!controller.signal.aborted) setState({ data, loading: false })
    }).catch(e => {
      if (controller.signal.aborted) return
      if (e instanceof ApiError && (e.status === 401 || (authDisabled && e.status === 403))) expired()
      else setState({ error: errorMessage(e), loading: false,
        retryable: !(e instanceof ApiError) || !e.status || e.status >= 500 || [408, 429].includes(e.status) })
    })
    return () => controller.abort()
  }, [loader, expired, attempt, authDisabled])
  const retry = useCallback(() => setAttempt(n => n + 1), [])
  return { ...state, retry }
}

function Diagnostics({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="diagnostics">{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
}
function Card({ title, children, subtitle }: { title: string; children: ReactNode; subtitle?: string }) {
  return <section className="card"><div className="card-heading"><h2>{title}</h2>{subtitle && <span className="subtle-label">{subtitle}</span>}</div>{children}</section>
}

function Console({ session, onSignOut, onExpired }: { session: Session; onSignOut: () => void; onExpired: (notice?: string) => void }) {
  const [page, setPage] = useState<Page>('Live')
  const [settingsRevision, setSettingsRevision] = useState(0)
  const [logoutBusy, setLogoutBusy] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  const camera = useResource(api.camera, onExpired, session.auth_disabled)
  const cameraRecoveryAttempts = useRef(0)
  useEffect(() => {
    if (camera.loading || (camera.error && !camera.retryable)) return
    if (!camera.error && camera.data?.mode !== 'live') return
    const recovering = !!camera.error || camera.data?.capabilities.some(c => c.id === 'ptz' && c.state === 'temporarily_unavailable')
    if (!recovering) cameraRecoveryAttempts.current = 0
    const delay = recovering ? [2500, 5000, 10000][cameraRecoveryAttempts.current] ?? 30000 : 30000
    function refresh() {
      if (document.hidden || navigator.onLine === false) return
      if (recovering) cameraRecoveryAttempts.current = Math.min(cameraRecoveryAttempts.current + 1, 3)
      camera.retry()
    }
    const timer = setTimeout(refresh, delay)
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('online', refresh)
    return () => {
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('online', refresh)
    }
  }, [camera.data, camera.loading, camera.error, camera.retryable, camera.retry])
  const recordings = useResource(api.recordings, onExpired, session.auth_disabled)
  const events = useResource(api.events, onExpired, session.auth_disabled)
  const connectionStatus = useResource(api.connectionStatus, onExpired, session.auth_disabled)
  useEffect(() => {
    if (connectionStatus.loading || (connectionStatus.error && !connectionStatus.retryable)) return
    const refresh = () => { if (!document.hidden && navigator.onLine !== false) connectionStatus.retry() }
    const timer = setTimeout(refresh, 15000)
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('online', refresh)
    return () => { clearTimeout(timer); document.removeEventListener('visibilitychange', refresh); window.removeEventListener('online', refresh) }
  }, [connectionStatus.data, connectionStatus.loading, connectionStatus.error, connectionStatus.retryable, connectionStatus.retry])
  const needsAttention = camera.data?.mode === 'demo' || !!connectionStatus.error || connectionStatus.data?.checks.some(c => c.status === 'error' || c.status === 'waiting' || c.status === 'unknown')
  const cameraProblem = connectionStatus.data?.checks.find(c => c.status === 'error')
  const liveDiagnostics = <div className="viewer-diagnostics">
    {camera.error ? <><span role="alert" title={camera.error}>Camera unavailable: {camera.error}</span><button onClick={camera.retry}>Retry camera</button></>
      : <button className="text-button" title={cameraProblem?.detail ?? 'Open camera connection checklist'} onClick={() => navigate('Settings')}>{cameraProblem ? cameraProblem.title : connectionStatus.loading || camera.loading ? 'Checking connection…' : needsAttention ? 'Check settings' : 'Connection checks'}</button>}
  </div>
  const system = useResource(api.system, onExpired)
  const health = useResource(api.health, onExpired)
  const resources = [['Camera', camera], ['Recordings', recordings], ['Events', events], ['System', system], ['API health', health]] as const
  async function logout() {
    setLogoutBusy(true); setLogoutError('')
    try { await api.logout(session.csrf_token); onSignOut() }
    catch (e) { if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) onExpired(); else setLogoutError(errorMessage(e)) }
    finally { setLogoutBusy(false) }
  }
  function navigate(next: Page) {
    setPage(next)
    if (next === 'History' && page !== 'History') { recordings.retry(); events.retry() }
    requestAnimationFrame(() => heading.current?.focus())
  }
  const diagnostic = (value: string) => system.data ? value : system.loading ? 'Loading…' : 'Unavailable'
  return <div className={`app-shell page-${page.toLowerCase()}`}><a className="skip-link" href="#main">Skip to content</a>
    <header className="app-header"><Brand /><nav aria-label="Main navigation">{(['Live', 'History', 'Settings'] as Page[]).map(item => <button key={item} aria-label={item} aria-describedby={item === 'Settings' && needsAttention ? 'settings-attention' : undefined} title={item} aria-current={page === item ? 'page' : undefined} onClick={() => navigate(item)}><Icon name={item} size={18} /><span>{item}</span>{item === 'Settings' && needsAttention && <span id="settings-attention" className="settings-badge" role="img" aria-label="Settings need attention">!</span>}</button>)}</nav><button className="text-button" onClick={logout} disabled={logoutBusy}>{logoutBusy ? 'Ending session…' : session.auth_disabled ? 'End session' : 'Sign out'}</button></header>
    <div className="main-shell">
      <main id="main" className="content"><div className={page === 'Live' ? 'sr-only' : 'page-heading'}><div><h1 tabIndex={-1} ref={heading}>{page === 'Live' ? 'Camera' : page === 'History' ? 'History' : 'Settings'}</h1>{page !== 'Live' && <p className="muted">{page === 'History' ? 'Recordings and motion events.' : 'Connection checks run automatically.'}</p>}</div></div>
        {session.auth_disabled && <div role="alert" className="error-message auth-warning"><details><summary><strong>Console login is disabled.</strong> Network access grants camera & firewall control.</summary><p>Anyone who can reach this console can view/control the camera and change firewall rules. Restrict access to your trusted local/Tailscale network.</p></details></div>}
        {logoutError && <p role="alert" className="error-message">Sign out failed: {logoutError} You are still signed in.</p>}
        {page !== 'Live' && resources.filter(([, r]) => r.error).map(([name, r]) => <div role="alert" className="resource-error" key={name}><div><strong>{name} unavailable</strong><p>{r.error}</p></div><button onClick={r.retry}>Retry {name.toLowerCase()}</button></div>)}
        {page === 'Live' && <LiveCamera camera={camera.data} session={session} onExpired={onExpired} onRefresh={camera.retry} refreshing={camera.loading} diagnostics={liveDiagnostics} onSettings={() => navigate('Settings')} />}
        {page === 'History' && <div className="history-grid"><RecordingHistory data={recordings.data} loading={recordings.loading} error={recordings.error} onRefresh={recordings.retry} session={session} onExpired={onExpired} />
          <EventHistory data={events.data} loading={events.loading} onRefresh={events.retry} /></div>}
        {page === 'Settings' && <>
          <SetupChecklist {...connectionStatus} onRefresh={connectionStatus.retry} system={system.data} events={events.data} />
          <ConnectionSettings session={session} onExpired={onExpired} activeMode={camera.data?.mode} checks={connectionStatus.data?.checks} discovered={connectionStatus.data?.discovered} onSaved={() => { camera.retry(); connectionStatus.retry(); events.retry(); system.retry(); setSettingsRevision(n => n + 1) }} />
          <FeatureSettings session={session} onExpired={onExpired} onSaved={() => { camera.retry(); connectionStatus.retry(); events.retry(); system.retry(); setSettingsRevision(n => n + 1) }} />
          <details className="advanced-settings"><summary>Network access & recording storage (optional for video)</summary><div className="settings-grid"><CameraInternet key={settingsRevision} session={session} onExpired={onExpired} /><RecordingStorage key={settingsRevision} session={session} onExpired={onExpired} /></div></details>
          <details className="advanced-settings"><summary>Advanced diagnostics</summary><div className="settings-grid"><Card title="Camera identity" subtitle="UNVERIFIED"><Diagnostics rows={[
          ['Display name', camera.data?.name ?? 'Unavailable'], ['Model', camera.data?.model ?? 'Unverified'], ['Hardware version', camera.data?.hardware_version ?? 'Unverified'], ['Firmware', camera.data?.firmware ?? 'Unverified'], ['Hardware verified', 'No'], ['Connection', camera.data?.connection.replaceAll('_', ' ') ?? 'Unavailable'],
        ]} /><p className="fine">The display name is not proof of device identity. Firmware and hardware details require real-device verification.</p></Card><Card title="System & storage"><Diagnostics rows={[
          ['Mode', diagnostic(system.data?.mode === 'live' ? 'Live' : 'Demo')], ['Camera configured', diagnostic(system.data?.camera_configured ? 'Yes' : 'No')], ['Recording armed', diagnostic(system.data?.recording_armed ? 'Yes · motion clips armed · server reported' : 'No · motion clips not armed')], ['Storage', diagnostic(system.data?.storage.configured ? 'Configured · server reported' : 'Not configured')], ['Server version', system.data?.version ?? 'Unavailable'], ['API health', health.data ? health.data.mode === 'demo' ? 'OK · demo API only' : 'OK · live API' : health.loading ? 'Checking…' : 'Unavailable'],
        ]} /><p className="fine">A healthy API does not indicate a connected or working camera.</p></Card><Card title="Events & integrations"><Diagnostics rows={[
          ['Event subscription', subscriptionLabel(events.data?.subscription)], ['Event history', events.data ? `${events.data.items.length} received · server history` : 'Unavailable'], ['Video / hardware control routes', camera.data?.mode === 'live' ? 'Authenticated stream / bounded PTZ' : 'Not configured'], ['Public media routes', 'None'],
        ]} /><p className="fine">Events and motion clips can be enabled separately above. Subscription status is not proof of motion delivery.</p></Card><Card title="Feature boundaries"><p className="muted">Snapshots use the playing browser frame. Audio depends on stream negotiation. Auto tracking and person detection are camera-side settings managed in the Tapo app.</p><p className="fine">Connection credentials and addresses can be saved above; camera changes require API + media recreation. Deployment authentication and private storage paths stay server-managed. Camera diagnostics and video recover automatically while visible and online; movement and manual recording commands are never replayed.</p></Card></div></details></>}
      </main>
    </div>
  </div>
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [authDisabled, setAuthDisabled] = useState(false)
  const [checking, setChecking] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setChecking(true); setError('')
    api.session(controller.signal).then(s => { if (!controller.signal.aborted) { setAuthDisabled(s.auth_disabled === true); setSession(s) } }).catch(e => {
      if (!controller.signal.aborted) {
        if (e instanceof ApiError && e.status === 401) setAuthDisabled(false)
        else setError(errorMessage(e))
      }
    }).finally(() => { if (!controller.signal.aborted) setChecking(false) })
    return () => controller.abort()
  }, [attempt])
  const expired = useCallback((message?: string) => { setSession(null); setNotice(message ?? 'Your session has ended. Please sign in again.') }, [])
  if (checking || error) return <main className="startup" id="main"><Brand /><div className="card"><h1>{checking ? 'Opening your workspace…' : 'Unable to check your session'}</h1>{checking ? <p role="status">Contacting the server…</p> : <><p role="alert" className="error-message">{error}</p><button className="primary" onClick={() => setAttempt(n => n + 1)}>Retry connection</button></>}</div><DemoNotice /></main>
  if (!session && authDisabled) return <main className="startup" id="main"><Brand /><div className="card"><h1>Session ended</h1><p role="status">Console login is disabled. Reconnecting does not require a password.</p><button className="primary" onClick={() => setAttempt(n => n + 1)}>Reconnect</button></div></main>
  if (!session) return <Login notice={notice} onLogin={s => { setNotice(''); setAuthDisabled(s.auth_disabled === true); setSession(s) }} />
  return <Console session={session} onExpired={expired} onSignOut={() => { setSession(null); setNotice('You have been signed out.') }} />
}

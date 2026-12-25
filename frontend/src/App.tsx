import { useCallback, useEffect, useRef, useState } from 'react'
import { useTheme } from './theme'
import type { FormEvent, ReactNode } from 'react'
import { api, ApiError } from './api'
import type { Session } from './api'
import CameraInternet from './CameraInternet'
import LiveCamera from './LiveCamera'
import RecordingHistory from './RecordingHistory'
import MotionRecording from './MotionRecording'
import { RecordingStorage } from './ManualRecording'
import EventHistory, { subscriptionLabel } from './EventHistory'
import FeatureSettings from './FeatureSettings'
import CameraSetup, { headline } from './CameraSetup'

type Page = 'Live' | 'History' | 'Settings'
// infra/nginx.conf must serve the app at each of these paths.
const pagePaths: Record<Page, string> = { Live: '/', History: '/history', Settings: '/settings' }
function currentPage(): Page {
  return (Object.keys(pagePaths) as Page[]).find(page => pagePaths[page] === window.location.pathname) ?? 'Live'
}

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
    </div></main>
  </div>
}

function ThemeSwitch() {
  const { theme, toggle } = useTheme()
  const next = theme === 'light' ? 'dark' : 'light'
  return <button className="text-button theme-switch" aria-label={`Switch to ${next} theme`} title={`Switch to ${next} theme`} onClick={toggle}>
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {theme === 'light' ? <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z" />
        : <><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></>}
    </svg>
  </button>
}

function Brand() { return <div className="brand"><Icon name="camera" size={20} /><span>Security Camera</span></div> }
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
  const [page, setPage] = useState<Page>(currentPage)
  const [settingsRevision, setSettingsRevision] = useState(0)
  // The motion switches save at once and the settings form saves on submit; each reloads the other.
  const [motionRevision, setMotionRevision] = useState(0)
  const [formRevision, setFormRevision] = useState(0)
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
    // Follow a camera that is being set up or coming back; idle otherwise.
    const watching = page === 'Settings' && headline(connectionStatus.data, connectionStatus.error).status !== 'ok'
    const timer = setTimeout(refresh, watching ? 4000 : 15000)
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('online', refresh)
    return () => { clearTimeout(timer); document.removeEventListener('visibilitychange', refresh); window.removeEventListener('online', refresh) }
  }, [page, connectionStatus.data, connectionStatus.loading, connectionStatus.error, connectionStatus.retryable, connectionStatus.retry])
  const connection = headline(connectionStatus.data, connectionStatus.error)
  const needsAttention = connection.status !== 'ok' && !(connectionStatus.loading && !connectionStatus.data)
  // Only a problem is shown above the video; the Settings badge points to connection trouble.
  const liveDiagnostics = camera.error ? <div role="alert" className="resource-error live-error"><div><strong>Camera unavailable</strong><p>{camera.error}</p></div><button onClick={camera.retry}>Retry camera</button></div> : null
  const system = useResource(api.system, onExpired)
  const health = useResource(api.health, onExpired)
  const resources = [['Camera', camera], ['Recordings', recordings], ['Events', events], ['System', system], ['API health', health]] as const
  async function logout() {
    setLogoutBusy(true); setLogoutError('')
    try { await api.logout(session.csrf_token); onSignOut() }
    catch (e) { if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) onExpired(); else setLogoutError(errorMessage(e)) }
    finally { setLogoutBusy(false) }
  }
  function saved() { camera.retry(); connectionStatus.retry(); events.retry(); system.retry(); health.retry(); setSettingsRevision(n => n + 1) }
  function navigate(next: Page) {
    if (window.location.pathname !== pagePaths[next]) window.history.pushState(null, '', pagePaths[next])
    showPage(next)
  }
  function showPage(next: Page) {
    setPage(next)
    if (next === 'History' && page !== 'History') { recordings.retry(); events.retry() }
    requestAnimationFrame(() => heading.current?.focus())
  }
  useEffect(() => {
    // The skip link's #main also fires popstate; only react to page changes.
    const onPopState = () => { const next = currentPage(); if (next !== page) showPage(next) }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  })
  const diagnostic = (value: string) => system.data ? value : system.loading ? 'Loading…' : 'Unavailable'
  return <div className={`app-shell page-${page.toLowerCase()}`}><a className="skip-link" href="#main">Skip to content</a>
    <header className="app-header"><Brand /><nav aria-label="Main navigation">{(['Live', 'History', 'Settings'] as Page[]).map(item => <button key={item} aria-label={item} aria-describedby={item === 'Settings' && needsAttention ? 'settings-attention' : undefined} title={item} aria-current={page === item ? 'page' : undefined} onClick={() => navigate(item)}><Icon name={item} size={18} /><span>{item}</span>{item === 'Settings' && needsAttention && <span id="settings-attention" className="settings-badge" role="img" aria-label="Settings need attention">!</span>}</button>)}</nav><div className="header-actions"><ThemeSwitch /><button className="text-button" onClick={logout} disabled={logoutBusy}>{logoutBusy ? 'Ending session…' : session.auth_disabled ? 'End session' : 'Sign out'}</button></div></header>
    <div className="main-shell">
      <main id="main" className="content"><h1 className="sr-only" tabIndex={-1} ref={heading}>{page === 'Live' ? 'Camera' : page === 'History' ? 'History' : 'Settings'}</h1>
        {session.auth_disabled && <div role="alert" className="error-message auth-warning"><details><summary><strong>Console login is disabled.</strong> Network access grants camera & firewall control.</summary><p>Anyone who can reach this console can view/control the camera and change firewall rules. Restrict access to your trusted local/Tailscale network.</p></details></div>}
        {logoutError && <p role="alert" className="error-message">Sign out failed: {logoutError} You are still signed in.</p>}
        {page !== 'Live' && resources.filter(([, r]) => r.error).map(([name, r]) => <div role="alert" className="resource-error" key={name}><div><strong>{name} unavailable</strong><p>{r.error}</p></div><button onClick={r.retry}>Retry {name.toLowerCase()}</button></div>)}
        {page === 'Live' && <LiveCamera camera={camera.data} session={session} onExpired={onExpired} diagnostics={liveDiagnostics} onSettings={() => navigate('Settings')} />}
        {page === 'History' && <div className="settings-stack history-stack">
          <RecordingHistory data={recordings.data} loading={recordings.loading} error={recordings.error} onRefresh={() => { recordings.retry(); events.retry() }} session={session} onExpired={onExpired} />
          <EventHistory data={events.data} loading={events.loading} /></div>}
        {page === 'Settings' && <div className="settings-stack">
          <CameraSetup session={session} onExpired={onExpired} data={connectionStatus.data} loading={connectionStatus.loading} error={connectionStatus.error} onRefresh={connectionStatus.retry} onSaved={saved} />
          <MotionRecording key={`motion-${settingsRevision}-${formRevision}`} session={session} events={events.data} onExpired={onExpired} onSaved={() => { events.retry(); system.retry(); setMotionRevision(n => n + 1) }} />
          <FeatureSettings key={`features-${settingsRevision}-${motionRevision}`} session={session} onExpired={onExpired} onSaved={() => { events.retry(); system.retry(); setFormRevision(n => n + 1) }} />
          <CameraInternet key={settingsRevision} session={session} onExpired={onExpired} />
          <details className="advanced-settings"><summary>Technical details</summary><div className="settings-grid">
            <Card title="Connection"><Diagnostics rows={[
              ...(connectionStatus.data?.checks ?? []).map((c): [string, ReactNode] => [c.title, c.detail]),
              ['Video address', connectionStatus.data?.discovered?.rtsp_url ?? 'Not found'],
              ['Movement address', connectionStatus.data?.discovered?.onvif_url || 'Not found'],
              ['Motion event address', connectionStatus.data?.discovered?.onvif_events_origin || 'Not found'],
            ]} /></Card>
            <Card title="Camera and server"><Diagnostics rows={[
              ['Mode', camera.data ? camera.data.mode === 'live' ? 'Live camera' : 'Demo, no camera' : 'Unavailable'], ['Connection', camera.data?.connection.replaceAll('_', ' ') ?? 'Unavailable'],
              ['Model', camera.data?.model ?? 'Not reported'], ['Hardware version', camera.data?.hardware_version ?? 'Not reported'], ['Firmware', camera.data?.firmware ?? 'Not reported'],
              ['Camera clock', camera.data?.clock ? { ok: 'Correct', wrong: 'Wrong, being corrected', refused: 'Wrong; the camera refused the new time' }[camera.data.clock] : 'Not checked yet'],
              ['Motion events', subscriptionLabel(events.data?.subscription)], ['Recording on motion', diagnostic(system.data?.recording_armed ? 'Ready' : 'Not active')],
              ['Server', health.data ? 'Running' : health.loading ? 'Checking…' : 'Unavailable'], ['Server version', system.data?.version ?? 'Unavailable'],
            ]} /></Card>
            <RecordingStorage key={settingsRevision} session={session} onExpired={onExpired} />
          </div></details></div>}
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
  if (checking || error) return <main className="startup" id="main"><Brand /><div className="card"><h1>{checking ? 'Opening your workspace…' : 'Unable to check your session'}</h1>{checking ? <p role="status">Contacting the server…</p> : <><p role="alert" className="error-message">{error}</p><button className="primary" onClick={() => setAttempt(n => n + 1)}>Retry connection</button></>}</div></main>
  if (!session && authDisabled) return <main className="startup" id="main"><Brand /><div className="card"><h1>Session ended</h1><p role="status">Console login is disabled. Reconnecting does not require a password.</p><button className="primary" onClick={() => setAttempt(n => n + 1)}>Reconnect</button></div></main>
  if (!session) return <Login notice={notice} onLogin={s => { setNotice(''); setAuthDisabled(s.auth_disabled === true); setSession(s) }} />
  return <Console session={session} onExpired={expired} onSignOut={() => { setSession(null); setNotice('You have been signed out.') }} />
}

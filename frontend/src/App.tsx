import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { api, ApiError, capabilityIds } from './api'
import type { Camera, CapabilityId, Session } from './api'

type Page = 'Live' | 'History' | 'Settings'
const labels: Record<CapabilityId, string> = {
  live_video: 'Live video', audio: 'Audio', ptz: 'Pan & tilt', manual_recording: 'Manual recording',
  motion_events: 'Motion events', auto_tracking: 'Auto tracking', snapshot: 'Snapshot',
}
const unavailable = 'Unavailable in this demo. No camera control routes are implemented.'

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

function DemoNotice() {
  return <aside className="demo-notice" aria-label="Demo mode notice">
    <span className="notice-icon"><Icon name="lock" /></span>
    <div><strong>Demo mode · No camera connected</strong><p>Camera-free foundation. No live footage, hardware verification, or camera controls are available.</p></div>
    <span className="badge">DEMO</span>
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
    <div className="login-story"><Brand /><div><span className="eyebrow">YOUR CAMERA WORKSPACE</span><h1>A clearer view.<br /><span>When you’re ready.</span></h1><p>A simple place for live viewing, recordings, and camera diagnostics. This foundation is intentionally camera-free.</p></div><p className="fine">Tapo C200C console · Demo foundation</p></div>
    <main className="login-main" id="main"><div className="login-card"><span className="icon-tile"><Icon name="lock" size={28} /></span><h2>Sign in to your console</h2><p className="muted">Use the credentials configured on your server.</p>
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

function Brand() { return <div className="brand"><span className="brand-mark"><Icon name="camera" /></span><span>Camera<span className="brand-light">Console</span><small>PERSONAL WORKSPACE</small></span></div> }
function errorMessage(e: unknown) { return e instanceof Error ? e.message : 'Something went wrong. Please try again.' }

function useResource<T>(loader: (signal?: AbortSignal) => Promise<T>, expired: () => void) {
  const [state, setState] = useState<{ data?: T; error?: string; loading: boolean }>({ loading: true })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setState({ loading: true })
    loader(controller.signal).then(data => {
      if (!controller.signal.aborted) setState({ data, loading: false })
    }).catch(e => {
      if (controller.signal.aborted) return
      if (e instanceof ApiError && e.status === 401) expired()
      else setState({ error: errorMessage(e), loading: false })
    })
    return () => controller.abort()
  }, [loader, expired, attempt])
  return { ...state, retry: () => setAttempt(n => n + 1) }
}

function Diagnostics({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="diagnostics">{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
}
function Card({ title, children, subtitle }: { title: string; children: ReactNode; subtitle?: string }) {
  return <section className="card"><div className="card-heading"><h2>{title}</h2>{subtitle && <span className="subtle-label">{subtitle}</span>}</div>{children}</section>
}
function DisabledControl({ children, reason, id }: { children: ReactNode; reason: string; id: string }) {
  return <div className="disabled-control"><button disabled aria-describedby={id}>{children}</button><p id={id}>{reason}</p></div>
}

function Live({ camera }: { camera?: Camera }) {
  const reason = (id: CapabilityId) => camera?.capabilities.find(c => c.id === id)?.reason || 'Capability not verified. No hardware evidence is available.'
  return <div className="live-grid"><div className="live-main">
    <section className="viewer" aria-label="Offline video placeholder">
      <div className="viewer-top"><span><Icon name="camera" size={18} />{camera?.name ?? 'Camera'}</span><span className="status-chip">No stream</span></div>
      <div className="viewer-empty"><span className="offline-icon"><Icon name="off" size={48} /></span><h2>No video source configured</h2><p>This is an offline placeholder, not a live feed.<br />No camera or simulated footage is being displayed.</p><span className="outline-badge">HARDWARE NOT VERIFIED</span></div>
      <div className="viewer-bottom"><span>VIDEO SOURCE <strong>Not configured</strong></span><span>CAMERA CONTROLS <strong>Unavailable</strong></span></div>
    </section>
    <div className="media-controls" aria-label="Media controls">{(['manual_recording', 'snapshot', 'audio'] as const).map(id => <DisabledControl key={id} id={`control-${id}`} reason={reason(id)}>{id === 'manual_recording' ? 'Start recording' : labels[id]}</DisabledControl>)}</div>
    <p className="fine control-explanation"><Icon name="lock" size={15} />{unavailable}</p>
    <Card title="Camera capabilities" subtitle="UNVERIFIED"><p className="muted compact">Hardware support has not been established. Unknown does not mean supported.</p><div className="capability-list">{capabilityIds.map(id => {
      const cap = camera?.capabilities.find(c => c.id === id)
      return <div className="capability" key={id}><div><strong>{cap?.name ?? labels[id]}</strong><p>{reason(id)}</p></div><span className="unknown-badge">Unknown</span></div>
    })}</div></Card>
  </div><div className="live-side">
    <Card title="Pan & tilt" subtitle="DISABLED"><p className="muted compact">Movement requires verified camera support and control routes.</p><div className="dpad" role="group" aria-label="Pan and tilt controls">{['Tilt up', 'Pan left', 'Center camera', 'Pan right', 'Tilt down'].map((label, i) => <button key={label} disabled aria-label={label} aria-describedby="ptz-reason" className={`direction direction-${i}`}>{['↑', '←', '·', '→', '↓'][i]}</button>)}</div><p className="fine" id="ptz-reason">{reason('ptz')}</p><DisabledControl id="tracking-reason" reason={reason('auto_tracking')}>Auto tracking</DisabledControl></Card>
    <Card title="Connection details"><Diagnostics rows={[
      ['Mode', 'Demo'], ['Connection', camera ? 'Not configured' : 'Not available'], ['Hardware', 'Not verified'], ['Model', 'Unverified'],
    ]} /><p className="fine">{camera?.message ?? 'Waiting for camera diagnostics. No connection has been assumed.'}</p></Card>
  </div></div>
}

function Console({ session, onSignOut, onExpired }: { session: Session; onSignOut: () => void; onExpired: () => void }) {
  const [page, setPage] = useState<Page>('Live')
  const [logoutBusy, setLogoutBusy] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  const camera = useResource(api.camera, onExpired)
  const recordings = useResource(api.recordings, onExpired)
  const events = useResource(api.events, onExpired)
  const system = useResource(api.system, onExpired)
  const health = useResource(api.health, onExpired)
  const resources = [['Camera', camera], ['Recordings', recordings], ['Events', events], ['System', system], ['API health', health]] as const
  async function logout() {
    setLogoutBusy(true); setLogoutError('')
    try { await api.logout(session.csrf_token); onSignOut() }
    catch (e) { if (e instanceof ApiError && e.status === 401) onExpired(); else setLogoutError(errorMessage(e)) }
    finally { setLogoutBusy(false) }
  }
  function navigate(next: Page) { setPage(next); requestAnimationFrame(() => heading.current?.focus()) }
  const diagnostic = (value: string) => system.data ? value : system.loading ? 'Loading…' : 'Unavailable'
  return <div className="app-shell"><a className="skip-link" href="#main">Skip to content</a>
    <aside className="sidebar"><Brand /><div className="workspace-label">WORKSPACE</div><nav aria-label="Main navigation">{(['Live', 'History', 'Settings'] as Page[]).map(item => <button key={item} aria-current={page === item ? 'page' : undefined} onClick={() => navigate(item)}><Icon name={item} /><span>{item}</span>{page === item && <span className="nav-dot" />}</button>)}</nav><div className="sidebar-footer"><div className="device-mini"><span className="icon-tile"><Icon name="camera" /></span><div><strong>Tapo C200C</strong><small>Hardware not verified</small></div></div><div className="demo-footer"><span className="small-dot" />Demo foundation <span>v0.1.0</span></div></div></aside>
    <div className="main-shell"><header className="topbar"><span className="breadcrumb">Workspace <span>/</span> <strong>{page}</strong></span><div className="topbar-actions"><span className="badge">DEMO</span><button className="text-button" onClick={logout} disabled={logoutBusy}>{logoutBusy ? 'Signing out…' : 'Sign out'}</button></div></header>
      <main id="main" className="content"><div className="page-heading"><div><span className="eyebrow">CAMERA CONSOLE</span><h1 tabIndex={-1} ref={heading}>{page === 'Live' ? 'Live view' : page === 'History' ? 'History' : 'Settings & diagnostics'}</h1><p className="muted">{page === 'Live' ? 'Your camera workspace, without the guesswork.' : page === 'History' ? 'Server recordings and motion event history.' : 'An honest look at what is—and isn’t—configured.'}</p></div><span className="status-chip">Camera not configured</span></div>
        <DemoNotice />
        {logoutError && <p role="alert" className="error-message">Sign out failed: {logoutError} You are still signed in.</p>}
        {resources.filter(([, r]) => r.error).map(([name, r]) => <div role="alert" className="resource-error" key={name}><div><strong>{name} unavailable</strong><p>{r.error}</p></div><button onClick={r.retry}>Retry {name.toLowerCase()}</button></div>)}
        {resources.some(([, r]) => r.loading) && <p role="status" className="fine">Loading server diagnostics…</p>}
        {page === 'Live' && <Live camera={camera.data} />}
        {page === 'History' && <div className="history-grid"><Card title="Recordings" subtitle={recordings.data ? 'SOURCE: SERVER' : 'SOURCE: UNAVAILABLE'}><div className="empty-state"><span className="icon-tile"><Icon name="History" size={30} /></span><h3>{recordings.data ? 'No recordings yet' : recordings.loading ? 'Loading recordings…' : 'Recordings unavailable'}</h3><p>{recordings.data ? 'The server returned an empty recording library. Recording is not armed in this demo.' : 'No recording history can be confirmed until the server responds.'}</p><button disabled title={unavailable}>Start recording</button></div></Card><Card title="Motion events" subtitle={events.data ? 'NOT CONFIGURED' : 'UNAVAILABLE'}><div className="empty-state"><span className="icon-tile"><Icon name="camera" size={30} /></span><h3>{events.data ? 'No events to show' : events.loading ? 'Loading events…' : 'Events unavailable'}</h3><p>{events.data ? 'The server returned no events. An event subscription has not been configured.' : 'Event history could not be verified.'}</p><span className="outline-badge">NO EVENT SUBSCRIPTION</span></div></Card></div>}
        {page === 'Settings' && <div className="settings-grid"><Card title="Camera identity" subtitle="UNVERIFIED"><Diagnostics rows={[
          ['Display name', camera.data?.name ?? 'Unavailable'], ['Model', 'Unverified'], ['Hardware version', 'Unverified'], ['Firmware', 'Unverified'], ['Hardware verified', 'No'], ['Connection', camera.data ? 'Not configured' : 'Unavailable'],
        ]} /><p className="fine">The display name is not proof of device identity. Firmware and hardware details require real-device verification.</p></Card><Card title="System & storage"><Diagnostics rows={[
          ['Mode', diagnostic('Demo')], ['Camera configured', diagnostic('No')], ['Recording armed', diagnostic('No')], ['Storage', diagnostic('Not configured')], ['Server version', system.data?.version ?? 'Unavailable'], ['API health', health.data ? 'OK · demo API only' : health.loading ? 'Checking…' : 'Unavailable'],
        ]} /><p className="fine">A healthy API does not indicate a connected or working camera.</p></Card><Card title="Events & integrations"><Diagnostics rows={[
          ['Event subscription', events.data ? 'Not configured' : 'Unavailable'], ['Event history', events.data ? 'Empty · server response' : 'Unavailable'], ['Camera control routes', 'Not implemented'], ['Public media routes', 'None'],
        ]} /><p className="fine">This console does not expose a public stream or camera gateway.</p></Card><Card title="Demo boundaries"><p className="muted">This release provides authentication, navigation, and read-only diagnostics. It does not configure or operate camera hardware.</p><p className="fine">Recording, audio, pan & tilt, snapshots, and tracking remain disabled regardless of reported capability names. No mutation routes are called.</p></Card></div>}
        <footer className="content-footer"><span>Camera Console</span><span>Demo foundation · No hardware claims</span></footer>
      </main>
    </div>
  </div>
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [checking, setChecking] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setChecking(true); setError('')
    api.session(controller.signal).then(s => { if (!controller.signal.aborted) setSession(s) }).catch(e => {
      if (!controller.signal.aborted && !(e instanceof ApiError && e.status === 401)) setError(errorMessage(e))
    }).finally(() => { if (!controller.signal.aborted) setChecking(false) })
    return () => controller.abort()
  }, [attempt])
  const expired = useCallback(() => { setSession(null); setNotice('Your session has ended. Please sign in again.') }, [])
  if (checking || error) return <main className="startup" id="main"><Brand /><div className="card"><h1>{checking ? 'Opening your workspace…' : 'Unable to check your session'}</h1>{checking ? <p role="status">Contacting the server…</p> : <><p role="alert" className="error-message">{error}</p><button className="primary" onClick={() => setAttempt(n => n + 1)}>Retry connection</button></>}</div><DemoNotice /></main>
  if (!session) return <Login notice={notice} onLogin={s => { setNotice(''); setSession(s) }} />
  return <Console session={session} onExpired={expired} onSignOut={() => { setSession(null); setNotice('You have been signed out.') }} />
}

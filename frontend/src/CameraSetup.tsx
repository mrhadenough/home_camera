import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from './api'
import type { ConnectionSettings, ConnectionStatus, Session } from './api'

export type Headline = { status: 'ok' | 'error' | 'waiting'; title: string; detail: string }
const problemTitles: Record<string, string> = { credentials: 'Camera login failed', video: 'No video from the camera' }
const loginFields = ['router_password', 'camera_username', 'camera_password']

/** One sentence about the camera and the one thing to do next. */
export function headline(data?: ConnectionStatus, error?: string): Headline {
  if (error) return { status: 'waiting', title: 'Console is not responding', detail: 'Trying again automatically.' }
  if (!data) return { status: 'waiting', title: 'Checking the camera…', detail: 'This takes a few seconds.' }
  const get = (id: string) => data.checks.find(c => c.id === id)!
  const setup = get('configuration'), video = get('video')
  if (setup.status === 'error') return { status: 'error', title: 'Connect your camera', detail: 'Enter the details below. The camera and its addresses are found automatically.' }
  const problem = ['discovery', 'credentials', 'video'].map(get).find(c => c.status === 'error')
  if (video.status === 'ok') return { status: 'ok', title: 'Camera is working', detail: get('control').status === 'error' ? `Video is fine, but pan & tilt is not. ${get('control').detail}` : 'The server is receiving video.' }
  if (problem) return { status: 'error', title: problemTitles[problem.id] ?? problem.title, detail: problem.detail }
  if (setup.status === 'waiting') return { status: 'waiting', title: 'Starting the camera connection', detail: setup.detail }
  return { status: 'waiting', title: 'Connecting to the camera', detail: video.detail }
}

export default function CameraSetup({ session, onExpired, onSaved, onRefresh, data, loading, error }: {
  session: Session; onExpired: () => void; onSaved: () => void; onRefresh: () => void
  data?: ConnectionStatus; loading: boolean; error?: string
}) {
  const [settings, setSettings] = useState<ConnectionSettings>()
  const [draft, setDraft] = useState({ router: '', username: '', cameraIp: '', audio: true })
  const [routerPassword, setRouterPassword] = useState('')
  const [cameraPassword, setCameraPassword] = useState('')
  const [opened, setOpened] = useState<boolean>()
  const [busy, setBusy] = useState<'connect' | 'find' | 'apply'>()
  const [found, setFound] = useState<string[]>()
  const [problem, setProblem] = useState('')
  const [attempt, setAttempt] = useState(0)
  const controller = useRef(new AbortController())
  // Parent status polling replaces these callbacks; it must never reload the draft.
  const callbacks = useRef({ onExpired, onSaved })
  useEffect(() => { callbacks.current = { onExpired, onSaved } }, [onExpired, onSaved])

  function failed(e: unknown) {
    if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) callbacks.current.onExpired()
    else setProblem(e instanceof Error ? e.message : 'Something went wrong. Please try again.')
  }
  function load(value: ConnectionSettings) {
    setSettings(value)
    setDraft({ router: value.values.router_url, username: value.values.camera_username, cameraIp: '', audio: value.values.transcode_audio })
  }
  useEffect(() => {
    const request = controller.current = new AbortController()
    setProblem('')
    api.connections(request.signal).then(value => { if (!request.signal.aborted) load(value) })
      .catch(e => { if (!request.signal.aborted) failed(e) })
    return () => request.abort()
  }, [attempt, session.csrf_token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function waitUntilApplied(signal: AbortSignal) {
    // The server restarts itself, so failed requests are expected for a moment.
    for (let tries = 0; tries < 30; tries++) {
      await new Promise(resolve => setTimeout(resolve, 2000))
      if (signal.aborted) return
      try {
        const value = await api.connections(signal)
        if (!value.restart_required) { load(value); return }
      } catch (e) {
        if (signal.aborted) return
        if (e instanceof ApiError && (e.status === 401 || e.status === 403)) throw e
      }
    }
    throw new Error('Your settings are saved, but the camera service did not restart. Run "make camera-apply" on the server.')
  }
  async function connect(event: FormEvent) {
    event.preventDefault()
    if (busy || !settings) return
    const { signal } = controller.current
    setBusy('connect'); setProblem(''); setFound(undefined)
    try {
      const { applying, ...value } = await api.connect({
        router_url: settings.router_transport ? '' : draft.router.trim(), router_password: routerPassword || null,
        camera_username: draft.username.trim(), camera_password: cameraPassword || null,
        camera_ipv4: draft.cameraIp.trim(), transcode_audio: draft.audio,
      }, session.csrf_token, settings.revision, signal)
      if (signal.aborted) return
      setRouterPassword(''); setCameraPassword(''); setOpened(undefined); load(value)
      if (applying) { setBusy('apply'); await waitUntilApplied(signal) }
      if (!signal.aborted) callbacks.current.onSaved()
    } catch (e) {
      if (signal.aborted) return
      if (e instanceof ApiError && e.status === 412) setAttempt(n => n + 1)
      failed(e)
    } finally { if (!signal.aborted) setBusy(undefined) }
  }
  async function find() {
    const { signal } = controller.current
    setBusy('find'); setProblem(''); setFound(undefined)
    try {
      const { routers } = await api.findRouter(draft.router.trim(), session.csrf_token, signal)
      if (signal.aborted) return
      if (routers.length === 1) edit('router', routers[0])
      setFound(routers)
    } catch (e) { if (!signal.aborted) failed(e) } finally { if (!signal.aborted) setBusy(undefined) }
  }
  function edit<K extends keyof typeof draft>(key: K, value: (typeof draft)[K]) {
    setDraft(previous => ({ ...previous, [key]: value })); setOpened(true)
  }

  const now: Headline = busy === 'apply' ? { status: 'waiting', title: 'Applying your settings', detail: 'Video will be back in a few seconds.' } : headline(data, error)
  const bad = data?.checks.filter(c => c.status === 'error').flatMap(c => c.fields) ?? []
  const invalid = (field: string) => bad.includes(field as never) || undefined
  const configured = settings?.values.camera_mode === 'live'
  const open = busy !== 'apply' && !!settings && (opened ?? (!configured || loginFields.some(invalid)))
  const saved = 'Saved · leave empty to keep it'
  return <section className="card camera-setup" aria-labelledby="camera-setup-title">
    <h2 id="camera-setup-title" className="sr-only">Camera connection</h2>
    <div className={`setup-status setup-${now.status}`} role="status">
      <span className="status-dot" aria-hidden="true" /><div><strong>{now.title}</strong><p>{now.detail}</p></div>
    </div>
    {open && <form onSubmit={connect} aria-label="Connect camera" autoComplete="off">
      <fieldset disabled={!!busy}>
        {settings.router_transport ? <p className="fine">Router found automatically: {settings.router_transport.hostname}</p>
          : <div className="router-row"><label>Router address<input type="text" inputMode="url" required placeholder="192.168.1.42" value={draft.router} onChange={e => edit('router', e.target.value)} autoCapitalize="none" spellCheck={false} /></label>
            <button type="button" onClick={() => { void find() }}>{busy === 'find' ? 'Searching…' : 'Find it for me'}</button></div>}
        {found && <p className="fine" role="status">{found.length === 0 ? 'No router was found. Check that it has power, or enter its address.' : found.length === 1 ? 'Router found.' : 'More than one router was found. Choose yours:'}</p>}
        {found && found.length > 1 && <div className="setup-actions">{found.map(url => <button type="button" key={url} aria-pressed={draft.router === url} onClick={() => edit('router', url)}>{url.replace('http://', '')}</button>)}</div>}
        <label>Router password<input type="password" autoComplete="new-password" aria-invalid={invalid('router_password')} placeholder={settings.router_password_set ? saved : ''} value={routerPassword} onChange={e => { setRouterPassword(e.target.value); setOpened(true) }} /></label>
        <label>Camera username<input type="text" required aria-invalid={invalid('camera_username')} value={draft.username} onChange={e => edit('username', e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>
        <label>Camera password<input type="password" required={!settings.camera_password_set} autoComplete="new-password" aria-invalid={invalid('camera_password')} placeholder={settings.camera_password_set ? saved : ''} value={cameraPassword} onChange={e => { setCameraPassword(e.target.value); setOpened(true) }} /></label>
        <p className="fine">Use the Camera Account, not your Tapo login. In the Tapo app: Camera Settings → Advanced Settings → Camera Account.</p>
        <details><summary>More options</summary>
          <label>Camera IP address<input type="text" inputMode="decimal" placeholder={settings.values.camera_ipv4 || 'Found automatically'} value={draft.cameraIp} onChange={e => edit('cameraIp', e.target.value)} autoComplete="off" /></label>
          <p className="fine">Only needed when the router has more than one camera.</p>
          <label className="connection-check"><input type="checkbox" checked={draft.audio} onChange={e => edit('audio', e.target.checked)} />Convert sound so it plays in browsers</label>
        </details>
      </fieldset>
      <div className="setup-actions"><button type="submit" className="primary" disabled={!!busy}>{busy === 'connect' ? 'Finding the camera…' : 'Connect camera'}</button>
        {configured && <button type="button" className="text-button" disabled={!!busy} onClick={() => { setOpened(false); setRouterPassword(''); setCameraPassword(''); setProblem(''); load(settings) }}>Cancel</button>}</div>
    </form>}
    {problem && <p role="alert" className="error-message">{problem}</p>}
    {!settings && problem && <button type="button" onClick={() => setAttempt(n => n + 1)}>Try again</button>}
    {settings && !open && busy !== 'apply' && <div className="setup-actions"><button type="button" onClick={onRefresh} disabled={loading}>{loading ? 'Checking…' : 'Check again'}</button>
      <button type="button" className="text-button" onClick={() => setOpened(true)}>Change connection</button></div>}
  </section>
}

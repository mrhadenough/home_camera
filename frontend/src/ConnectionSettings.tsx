import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from './api'
import type { ConnectionSettings as Settings, ConnectionValues, Session } from './api'
import RouterNetworkStatus from './RouterNetworkStatus'

// URL.origin is "null" for RTSP. Compare normalized scheme/host/port instead,
// never paths: changing a stream path alone must not forward a secret to a new host.
function origin(value: string) {
  if (!value) return ''
  try {
    const url = new URL(value)
    const port = url.port || ({ 'http:': '80', 'https:': '443', 'rtsp:': '554' }[url.protocol] ?? '')
    return `${url.protocol}//${url.hostname.toLowerCase()}:${port}`
  } catch { return value }
}
function endpointError(values: ConnectionValues) {
  for (const key of ['router_url', 'rtsp_url', 'onvif_url', 'onvif_events_origin'] as const) {
    if (!values[key]) continue
    try {
      const url = new URL(values[key])
      const protocols = key === 'rtsp_url' ? ['rtsp:'] : ['http:', 'https:']
      if (!protocols.includes(url.protocol) || !url.hostname || url.username || url.password) throw new Error()
    } catch { return 'Use valid connection URLs without embedded credentials. RTSP URLs must use rtsp:// (not rtsps://). Enter passwords only in the password fields.' }
  }
  return ''
}

function routerFirewallUrl(value?: string) {
  if (!value || /[\s\\]/.test(value)) return undefined
  try {
    const url = new URL(value)
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password ||
      !['', '/'].includes(url.pathname) || url.search || url.hash) return undefined
    return new URL('/firewall', url.origin).href
  } catch { return undefined }
}


export default function ConnectionSettings({ session, onExpired, onSaved, activeMode }: {
  session: Session; onExpired: () => void; onSaved: () => void; activeMode?: 'demo' | 'live'
}) {
  const [settings, setSettings] = useState<Settings>()
  const [values, setValues] = useState<ConnectionValues>()
  const [routerPassword, setRouterPassword] = useState('')
  const [cameraPassword, setCameraPassword] = useState('')
  const [clearRouter, setClearRouter] = useState(false)
  const [clearCamera, setClearCamera] = useState(false)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [needsReload, setNeedsReload] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const controller = useRef<AbortController | null>(null)
  const saving = useRef(false)
  // Parent diagnostics refreshes may replace inline callbacks, not the saved draft.
  const callbacks = useRef({ onExpired, onSaved, authDisabled: session.auth_disabled })
  useEffect(() => { callbacks.current = { onExpired, onSaved, authDisabled: session.auth_disabled } }, [onExpired, onSaved, session.auth_disabled])
  const failed = useCallback((e: unknown) => {
    if (e instanceof ApiError && (e.status === 401 || (callbacks.current.authDisabled && e.status === 403))) callbacks.current.onExpired()
    else setError(e instanceof ApiError && e.status === 409
      ? 'Connection settings conflict. Reload the saved settings. Before changing destination, block camera Internet access and verify the old firewall is blocked.'
      : e instanceof ApiError && e.status === 422
        ? 'Invalid connection values. Check the addresses and re-enter the password for each changed destination, even if it is the same password.'
        : e instanceof ApiError && e.status === 502
          ? 'Router connection or credentials could not be verified. Check its address, reachability and administrator password. Reload saved connections before retrying.'
          : e instanceof Error ? e.message : 'Connection settings could not be saved.')
  }, [])

  function clearPasswords() {
    setRouterPassword(''); setCameraPassword(''); setClearRouter(false); setClearCamera(false)
  }
  useEffect(() => {
    const request = new AbortController()
    controller.current = request
    saving.current = false; setBusy(false)
    setLoading(true); setError(''); setMessage('')
    api.connections(request.signal).then(data => {
      if (!request.signal.aborted) {
        setSettings(data); setValues(data.values); clearPasswords(); setNeedsReload(false)
      }
    }).catch(e => { if (!request.signal.aborted) failed(e) })
      .finally(() => { if (!request.signal.aborted) setLoading(false) })
    return () => request.abort()
  }, [attempt, session.csrf_token, failed]) // No polling: never replace an unsaved draft in the background.

  function update<K extends keyof ConnectionValues>(key: K, value: ConnectionValues[K]) {
    setValues(previous => previous && { ...previous, [key]: value })
    if (key === 'camera_mode' && value === 'live') setClearCamera(false)
    setError(''); setMessage('')
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!values || !settings || saving.current || loading || needsReload) return
    const invalidEndpoint = endpointError(values)
    const routerChanged = origin(values.router_url) !== origin(settings.values.router_url)
    const cameraChanged = (['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const)
      .some(key => origin(values[key]) !== origin(settings.values[key]))
    if (invalidEndpoint) { setError(invalidEndpoint); return }
    if (routerChanged && settings.router_password_set && !routerPassword && !clearRouter) {
      setError('Router destination changed. Re-enter the router password, even if unchanged, or explicitly clear it for a passwordless router.'); return
    }
    if (cameraChanged && settings.camera_password_set && !cameraPassword && !(clearCamera && values.camera_mode === 'demo')) {
      setError('Camera destination changed. Re-enter the camera password, even if unchanged, or explicitly clear it in demo mode.'); return
    }
    if (values.camera_mode === 'live' && !settings.camera_password_set && !cameraPassword) {
      setError('Live camera setup requires entering a camera password.'); return
    }
    saving.current = true; setBusy(true); setError(''); setMessage('')
    const request = controller.current!
    const payload = { ...values, router_password: clearRouter ? '' : routerPassword || null, camera_password: clearCamera ? '' : cameraPassword || null }
    // Discard entered secrets after every submission, including uncertain saves.
    clearPasswords()
    try {
      const data = await api.setConnections(payload, session.csrf_token, settings.revision, request.signal)
      if (!request.signal.aborted) {
        setSettings(data); setValues(data.values)
        setMessage('Connections saved. Router URL, password and camera IPv4 firewall target apply immediately. Camera account and stream settings require API + media recreation to become active.')
        callbacks.current.onSaved()
      }
    } catch (e) {
      if (!request.signal.aborted) { setNeedsReload(true); failed(e) }
    } finally {
      if (!request.signal.aborted) { saving.current = false; setBusy(false) }
    }
  }
  const dirty = values && (JSON.stringify(values) !== JSON.stringify(settings?.values) || routerPassword !== '' || cameraPassword !== '' || clearRouter || clearCamera)
  const disabled = busy || loading || needsReload
  const firewallUrl = !loading && !needsReload ? routerFirewallUrl(settings?.router_transport?.router_url ?? settings?.values.router_url) : undefined
  return <section className="card connection-settings" aria-labelledby="connections-title">
    <div className="card-heading"><h2 id="connections-title">Camera &amp; router connections</h2></div>
    <p className="muted">Deployment and security environment settings remain outside this UI: console authentication, trusted origins, network exposure and private storage paths are server-managed.</p>
    {loading && <p role="status">Loading connection settings…</p>}
    {settings?.router_transport && <RouterNetworkStatus session={session} onExpired={onExpired} />}
    {settings && <div className="connection-state">
      <p className="fine">Saved configuration revision: {settings.revision}. Editable fields change the saved configuration, not the active camera runtime. With automatic routing enabled, the read-only Router URL shows the hostname transport instead.</p>
      <p className="fine">Active camera mode: {activeMode ? activeMode === 'live' ? 'Live (server reported)' : 'Demo (server reported)' : 'Not reported'}. Active camera endpoints and account are not reported here.</p>
      {firewallUrl && <p><a href={firewallUrl} target="_blank" rel="noopener noreferrer">Open router firewall</a><span className="fine"> · Opens the configured router transport in a new tab. Your browser needs LAN/VPN access; router login may be required. Changes there can make the console’s saved policy out of date.</span></p>}
      {settings.restart_required ? <div role="status" className="info-message"><strong>Camera restart required · Saved is not active.</strong><p>Stop recording before recreating both API and media services to apply the saved camera account, endpoints, mode, audio and event origin. Reconnect this console after recreation. Run on the deployment host:</p><code>{settings.router_transport ? 'make camera-apply' : 'docker compose up -d --force-recreate api media'}</code></div>
        : <p className="fine">No camera restart pending according to the server.</p>}
    </div>}
    {values && <form onSubmit={save} aria-label="Camera & router connections" autoComplete="off">
      <fieldset disabled={disabled}>
        <legend>Router · applies immediately</legend>
        <div className="settings-fields">
          <label>Router URL<input type="text" inputMode="url" placeholder="http://esp32-nat-router.local" value={settings?.router_transport?.router_url ?? values.router_url} disabled={Boolean(settings?.router_transport)} aria-describedby="router-routing-help" onChange={e => update('router_url', e.target.value)} autoCapitalize="none" spellCheck={false} /></label>
          <label>Router password<input type="password" autoComplete="new-password" value={routerPassword} disabled={clearRouter} onChange={e => { setRouterPassword(e.target.value); setMessage('') }} aria-describedby="router-password-help" /></label>
          <label>Camera IPv4<input type="text" inputMode="decimal" value={values.camera_ipv4} onChange={e => update('camera_ipv4', e.target.value)} autoComplete="off" /></label>
        </div>
        {settings?.router_transport ? <div id="router-routing-help" className="fine"><p>Automatic router transport: <code>{settings.router_transport.router_url}</code>. The discovery panel above reports the current IP and whether this transport is ready. This name routes camera and firewall traffic; it is not proof of connectivity.</p><details><summary>Saved firewall restoration identity</summary><p><code>{settings.values.router_url}</code> is retained only as the saved policy identity so existing firewall locks, snapshots and restoration plans remain valid. It is not the current transport address. Matching saved camera endpoints use the hostname transport at runtime.</p></details></div>
          : <div id="router-routing-help" className="info-message"><p>Automatic router routing is not enabled. The Router URL above is the saved literal destination, not an address detected from mDNS. If it is outdated, do not assume camera or firewall connectivity.</p><p>After deploying this version, enable monitoring once on the Linux Docker host for the trusted esp32-nat-router.local name:</p><code>make camera-monitor-enable MONITOR_ARGS=--trust-mdns</code><p>The host needs native mDNS and a systemd user manager; boot/logout monitoring also needs administrator-approved lingering. This browser cannot enable host-side routing.</p></div>}
        <p id="router-password-help" className="fine">Router password: {settings?.router_password_set ? 'Saved on server' : 'Not set'}. Blank preserves the saved password; passwords are never fetched or displayed.</p>
        <label className="connection-check"><input type="checkbox" checked={clearRouter} onChange={e => { setClearRouter(e.target.checked); setRouterPassword(''); setMessage('') }} />Clear saved router password (passwordless router)</label>
        <p className="fine">Camera IPv4 is the router firewall target: it applies immediately, not to the camera account, and does not change stream endpoints. Use reserved LAN IP addresses or enable the host watcher; Docker may not resolve .local names on its own. The hostname placeholder is not proof of detection. Console controls use the server; the firewall link opens the router directly only when selected.</p>
      </fieldset>
      <fieldset disabled={disabled}>
        <legend>Camera · saved now, requires API + media recreation</legend>
        <p className="fine">These are the console’s credentials for an existing local camera account. Saving does NOT change the camera account password or the Tapo-cloud password. Camera account, endpoints, mode, audio and event origin changes only apply after recreating both services. Stop recording before recreation and reconnect this console afterward.</p>
        <div className="settings-fields">
          <label>Saved camera mode<select value={values.camera_mode} onChange={e => update('camera_mode', e.target.value as 'demo' | 'live')}><option value="demo">Demo</option><option value="live">Live</option></select></label>
          <label>RTSP URL<input type="text" inputMode="url" value={values.rtsp_url} onChange={e => update('rtsp_url', e.target.value)} autoCapitalize="none" spellCheck={false} /></label>
          <label>ONVIF URL<input type="text" inputMode="url" value={values.onvif_url} onChange={e => update('onvif_url', e.target.value)} autoCapitalize="none" spellCheck={false} /></label>
          <label>ONVIF events origin<input type="text" inputMode="url" value={values.onvif_events_origin} onChange={e => update('onvif_events_origin', e.target.value)} autoCapitalize="none" spellCheck={false} /></label>
          <label>Camera username<input type="text" value={values.camera_username} onChange={e => update('camera_username', e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} /></label>
          <label>Camera password<input type="password" autoComplete="new-password" value={cameraPassword} disabled={clearCamera} onChange={e => { setCameraPassword(e.target.value); setMessage('') }} aria-describedby="camera-password-help" /></label>
        </div>
        <p id="camera-password-help" className="fine">Camera password: {settings?.camera_password_set ? 'Saved on server' : 'Not set'}. Blank preserves the saved password; enter a password only to replace it.</p>
        {values.camera_mode === 'demo' && <label className="connection-check"><input type="checkbox" checked={clearCamera} onChange={e => { setClearCamera(e.target.checked); setCameraPassword(''); setMessage('') }} />Clear saved camera password (demo only)</label>}
        <label className="connection-check"><input type="checkbox" checked={values.transcode_audio} onChange={e => update('transcode_audio', e.target.checked)} />Transcode camera audio</label>
      </fieldset>
      <p className="fine">Changing destination origins (scheme, host or port, including the event port) requires re-entering the relevant password if one is saved, even if unchanged, so an existing secret is not forwarded to a new host. Explicit clearing is allowed for passwordless routers and demo cameras only. Block camera Internet access and verify the old firewall is blocked before changing destinations. Never put credentials in URLs.</p>
      <button type="submit" className="primary" disabled={disabled || !dirty}>{busy ? 'Saving connections…' : 'Save connections'}</button>
      {message && <p role="status" className="info-message">{message}</p>}
    </form>}
    {error && <p role="alert" className="error-message">{error}</p>}
    {needsReload && <div className="info-message"><p>The save was rejected or its outcome is uncertain. Reload saved connections before retrying; entered passwords have been discarded.</p><button type="button" disabled={loading} onClick={() => setAttempt(n => n + 1)}>Reload connections</button></div>}
    {!values && !loading && <button type="button" onClick={() => setAttempt(n => n + 1)}>Retry connections</button>}
  </section>
}

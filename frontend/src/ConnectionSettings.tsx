import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from './api'
import type { ConnectionCheck, ConnectionSettings as Settings, ConnectionValues, DiscoveredConnections, Session } from './api'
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

// Show the authorized transport, but keep durable policy identities in saved
// values so DHCP changes do not migrate credentials or firewall restoration keys.
function endpointHost(value: string, from: string, to: string) {
  if (!value || !from || !to) return value
  try {
    const url = new URL(value)
    if (url.hostname !== from) return value
    url.hostname = to
    return url.href.replace(/\/$/, value.endsWith('/') ? '/' : '')
  } catch { return value }
}


export default function ConnectionSettings({ session, onExpired, onSaved, activeMode, checks, discovered }: {
  session: Session; onExpired: () => void; onSaved: () => void; activeMode?: 'demo' | 'live'; checks?: ConnectionCheck[]; discovered?: DiscoveredConnections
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
  const [autoFields, setAutoFields] = useState<string[]>([])
  const [routerHintDismissed, setRouterHintDismissed] = useState(false)
  const savedDiscovery = useRef<DiscoveredConnections | undefined>(undefined)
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
        setSettings(data); setValues(data.values); clearPasswords(); setNeedsReload(false); setAutoFields([]); savedDiscovery.current = undefined
      }
    }).catch(e => { if (!request.signal.aborted) failed(e) })
      .finally(() => { if (!request.signal.aborted) setLoading(false) })
    return () => request.abort()
  }, [attempt, session.csrf_token, failed]) // No polling: never replace an unsaved draft in the background.

  useEffect(() => {
    if (!discovered || discovered === savedDiscovery.current || !settings || !values || busy || loading || needsReload) return
    // Addresses are derived independently of the account draft. A user can type
    // their login while discovery finishes; never replace those entered values
    // or apply a result to an edited router/camera selector.
    if (values.router_url !== settings.values.router_url ||
        (values.camera_ipv4 !== settings.values.camera_ipv4 && !autoFields.includes('camera_ipv4'))) return
    const videoWorking = checks?.some(c => c.id === 'video' && c.status === 'ok')
    const routerHost = (() => { try { return new URL(settings.values.router_url).hostname } catch { return '' } })()
    const transportHost = settings.router_transport?.hostname || routerHost
    try { if (![routerHost, transportHost].includes(new URL(discovered.rtsp_url).hostname)) return } catch { return }
    if (values.camera_ipv4 && values.camera_ipv4 !== discovered.camera_ipv4) return
    const next = { ...values }
    const filled: string[] = []
    for (const field of ['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const) {
      const current = values[field]
      let currentHost = ''
      try { currentHost = new URL(current).hostname } catch { /* Missing address. */ }
      if (current && ![routerHost, transportHost].includes(currentHost)) continue
      if (field === 'rtsp_url' && current && videoWorking) continue
      const candidate = field === 'onvif_events_origin' && !discovered.onvif_url ? '' : discovered[field]
      let detected = currentHost === transportHost ? endpointHost(candidate, routerHost, transportHost)
        : endpointHost(candidate, transportHost, routerHost)
      // Keep the user's selected stream quality when only the mapped port changed.
      if (field === 'rtsp_url' && current) {
        try { const old = new URL(current); if (!['/stream1', '/stream2'].includes(old.pathname)) continue; const url = new URL(detected); url.pathname = old.pathname; detected = url.href } catch { /* Server-validated discovery remains authoritative. */ }
      }
      if (current !== detected) { next[field] = detected; filled.push(field) }
    }
    if (!values.camera_ipv4 && discovered.camera_ipv4) { next.camera_ipv4 = discovered.camera_ipv4; filled.push('camera_ipv4') }
    if (filled.length) {
      setValues(next)
      setAutoFields((['rtsp_url', 'onvif_url', 'onvif_events_origin', 'camera_ipv4'] as const).filter(field => next[field] !== settings.values[field]))
    }
  }, [discovered, settings, values, busy, loading, needsReload, checks, autoFields])


  function update<K extends keyof ConnectionValues>(key: K, value: ConnectionValues[K]) {
    setValues(previous => {
      if (!previous) return previous
      const next = { ...previous, [key]: value }
      if (key === 'router_url' && settings && routerFirewallUrl(String(value))) {
        // Changing the one shared router address must move its derived camera
        // endpoints too. Saving still requires explicit router/camera passwords.
        try {
          const oldHost = new URL(settings.values.router_url).hostname
          const newHost = new URL(String(value)).hostname
          for (const field of ['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const) {
            let managed = autoFields.includes(field)
            try { managed ||= new URL(settings.values[field]).hostname === oldHost } catch { /* Not configured. */ }
            if (managed && previous[field]) next[field] = endpointHost(previous[field], new URL(previous[field]).hostname, newHost)
          }
        } catch { /* A missing router identity is not authority to redirect a direct camera. */ }
      }
      return next
    })
    setAutoFields(previous => previous.filter(field => field !== key))
    if (key === 'camera_mode' && value === 'live') setClearCamera(false)
    setError(''); setMessage('')
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!values || !settings || saving.current || loading || needsReload) return
    const invalidEndpoint = endpointError(values)
    const routerChanged = origin(values.router_url) !== origin(settings.values.router_url)
    const cameraChanged = (['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const)
      .some(key => values[key] && origin(values[key]) !== origin(settings.values[key]))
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
        // Retained pre-save diagnostics must not revert freshly saved addresses.
        savedDiscovery.current = discovered
        setSettings(data); setValues(data.values); setAutoFields([])
        setMessage(data.restart_required ? 'Connections saved. Camera changes need to be applied on the server before video can use them. See the notice above.' : 'Connections saved. Connection checks are running automatically.')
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
  const reauthorizeCamera = autoFields.length > 0 && settings?.camera_password_set && !cameraPassword && values &&
    (['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const).some(key => values[key] && origin(values[key]) !== origin(settings.values[key]))
  const problem = (field: string) => (field === 'camera_password' && reauthorizeCamera) || checks?.find(check => check.status === 'error' && check.fields.includes(field))
  const fieldLabels: Record<string, string> = { camera_mode: 'Camera mode', camera_username: 'Camera username', camera_password: 'Camera password', rtsp_url: 'RTSP URL', onvif_url: 'ONVIF URL', onvif_events_origin: 'ONVIF events origin', router_url: 'Router URL', router_password: 'Router password', camera_ipv4: 'Camera IPv4' }
  const fieldProps = (field: string) => ({ id: `connection-${field}`, 'aria-label': fieldLabels[field], 'data-detected': autoFields.includes(field) || undefined, 'aria-invalid': problem(field) && !autoFields.includes(field) ? true : undefined, 'aria-describedby': problem(field) || autoFields.includes(field) ? `help-${field}` : undefined })
  const hint = (field: string, tooltip = false) => {
    const detected = autoFields.includes(field)
    if (!detected && !problem(field)) return null
    return <small id={`help-${field}`} role={tooltip ? 'tooltip' : undefined} className={`${detected ? 'detected-hint' : 'field-hint'}${tooltip ? ' field-tooltip' : ''}`}>
      {detected ? 'Detected automatically · save to use.' : field === 'camera_password' && reauthorizeCamera ? 'Re-enter the local camera password to authorize the detected address.' : field === 'router_password' ? 'Enter the router administrator password to detect camera addresses automatically.' : field === 'camera_password' ? 'Check the local camera password.' : 'Needs attention · check this value.'}
    </small>
  }
  const routerFieldProps = {
    onMouseEnter: () => setRouterHintDismissed(false),
    onFocusCapture: () => setRouterHintDismissed(false),
  }
  const routerNeedsAttention = ['router_url', 'router_password', 'camera_ipv4'].some(field => problem(field))
  const advancedNeedsAttention = ['rtsp_url', 'onvif_url', 'onvif_events_origin'].some(field => problem(field))
  const policyHost = (() => { try { return new URL(settings?.values.router_url ?? '').hostname } catch { return '' } })()
  const effectiveEndpoint = (value: string) => endpointHost(value, policyHost, settings?.router_transport?.hostname ?? policyHost)
  return <section className="card connection-settings" aria-labelledby="connections-title">
    <div className="card-heading"><h2 id="connections-title">Camera connection</h2></div>
    {loading && <p role="status">Loading connection settings…</p>}
    {settings?.restart_required && (!checks || checks.some(c => c.id === 'configuration' && c.status === 'waiting')) && <div role="status" className="info-message"><strong>Camera services are not ready for the saved settings.</strong><p>Checks retry automatically. If this notice persists after saving, an administrator needs to apply the settings on the server. Stop recordings before running:</p><code>make camera-apply</code><p className="fine">This restarts the camera services and interrupts video briefly. Reconnect this console afterward. The browser cannot safely restart server services.</p></div>}
    {values && <form onSubmit={save} aria-label="Camera & router connections" autoComplete="off">
      <details className="advanced-settings" open={routerNeedsAttention || undefined}><summary>Router & automatic discovery</summary>
        {settings?.router_transport && <RouterNetworkStatus session={session} onExpired={onExpired} />}
        <fieldset disabled={disabled}>
          <legend>Router · applies immediately</legend>
          <div className="settings-fields router-fields" data-tooltip-dismissed={routerHintDismissed || undefined} onKeyDown={e => { if (e.key === 'Escape') setRouterHintDismissed(true) }}>
            <label {...routerFieldProps}>Router URL<input {...fieldProps('router_url')} type="text" inputMode="url" placeholder="http://esp32-nat-router.local" value={settings?.router_transport?.router_url ?? values.router_url} disabled={Boolean(settings?.router_transport)} aria-describedby={`router-routing-help${problem('router_url') || autoFields.includes('router_url') ? ' help-router_url' : ''}`} onChange={e => update('router_url', e.target.value)} autoCapitalize="none" spellCheck={false} />{hint('router_url', true)}</label>
            <label {...routerFieldProps}>Router password<input {...fieldProps('router_password')} type="password" autoComplete="new-password" value={routerPassword} disabled={clearRouter} onChange={e => { setRouterPassword(e.target.value); setMessage('') }} aria-describedby={`router-password-help${problem('router_password') ? ' help-router_password' : ''}`} />{hint('router_password', true)}</label>
            <label {...routerFieldProps}>Camera IPv4<input {...fieldProps('camera_ipv4')} type="text" inputMode="decimal" value={values.camera_ipv4} onChange={e => update('camera_ipv4', e.target.value)} autoComplete="off" />{hint('camera_ipv4', true)}</label>
          </div>
          <p id="router-routing-help" className="fine">{settings?.router_transport ? 'Router address updates automatically using the trusted host watcher.' : 'Automatic router routing is not enabled. The saved address is used directly.'}</p>
          <p id="router-password-help" className="fine">Router password: {settings?.router_password_set ? 'Saved on server' : 'Not set'}. Blank keeps the saved password.</p>
          {problem('router_password') && <button type="submit" className="primary" disabled={disabled || !routerPassword}>{busy ? 'Checking router…' : 'Save password & detect camera'}</button>}
          <label className="connection-check"><input type="checkbox" checked={clearRouter} onChange={e => { setClearRouter(e.target.checked); setRouterPassword(''); setMessage('') }} />Clear saved router password (passwordless router)</label>
          <p className="fine">Camera IPv4 is only the firewall target, not the video address. Changing it does not change RTSP. Internet access is not required for local video.</p>
          {firewallUrl && <p><a href={firewallUrl} target="_blank" rel="noopener noreferrer">Open router firewall</a></p>}
        </fieldset>
        <details><summary>Host setup & routing details</summary>
          {settings?.router_transport ? <><p className="fine">Saved firewall restoration identity</p><code>{settings.values.router_url}</code><p className="fine">It is not the current transport address. Existing firewall restoration plans retain this identity.</p></> : <><p className="fine">An administrator can enable automatic address updates once on the Linux deployment host, on a trusted LAN:</p><code>make camera-monitor-enable MONITOR_ARGS=--trust-mdns</code><p className="fine">Requires native mDNS and a systemd user manager. Do not enable on an untrusted network.</p></>}
        </details>
      </details>
      {autoFields.length > 0 && <p className="info-message" role="status">Camera addresses detected automatically. {reauthorizeCamera ? 'Enter your camera password once to authorize the updated connection, then save.' : 'Save connections to use them.'}</p>}
      <fieldset disabled={disabled}>
        <legend>Camera account</legend>
        <p className="fine">Use the local Camera Account from the Tapo app, not your Tapo cloud login. Leave a saved password blank to keep it.</p>
        <div className="settings-fields">
          <label>Camera mode<select {...fieldProps('camera_mode')} value={values.camera_mode} onChange={e => update('camera_mode', e.target.value as 'demo' | 'live')}><option value="demo">Demo · no camera</option><option value="live">Live camera</option></select>{hint('camera_mode')}</label>
          <label>Camera username<input {...fieldProps('camera_username')} type="text" value={values.camera_username} onChange={e => update('camera_username', e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} />{hint('camera_username')}</label>
          <label>Camera password<input {...fieldProps('camera_password')} type="password" autoComplete="new-password" value={cameraPassword} disabled={clearCamera} onChange={e => { setCameraPassword(e.target.value); setMessage('') }} aria-describedby={problem('camera_password') ? 'camera-password-help help-camera_password' : 'camera-password-help'} />{hint('camera_password')}</label>
        </div>
        <p id="camera-password-help" className="fine">Camera password: {settings?.camera_password_set ? 'Saved on server. Blank keeps it.' : 'Not set · enter your local camera password.'}</p>
        <p className="fine">Video, movement and event addresses are detected from the router automatically. They share the router address; no separate IP or URI entry is needed.</p>
        <details className="advanced-settings" open={advancedNeedsAttention || undefined}><summary>Connection details & audio</summary>
          <dl className="diagnostics">
            {(['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const).map(field => <div key={field}>
              <dt>{fieldLabels[field]}</dt><dd><code {...fieldProps(field)} tabIndex={-1}>{effectiveEndpoint(values[field]) || 'Not detected'}</code>{hint(field)}</dd>
            </div>)}
          </dl>
          <label className="connection-check"><input type="checkbox" checked={values.transcode_audio} onChange={e => update('transcode_audio', e.target.checked)} />Transcode camera audio</label>
          {values.camera_mode === 'demo' && <label className="connection-check"><input type="checkbox" checked={clearCamera} onChange={e => { setClearCamera(e.target.checked); setCameraPassword(''); setMessage('') }} />Clear saved camera password (demo only)</label>}
          <p className="fine">ONVIF controls movement and events; it is not required for live video. Saving a password here does not change it on the camera.</p>
        </details>
      </fieldset>
      <details className="advanced-settings"><summary>How saved settings work</summary><p className="fine">Active camera mode: {activeMode === 'live' ? 'Live (server reported)' : activeMode === 'demo' ? 'Demo (server reported)' : 'Not reported'}. Camera changes require a server restart; router changes apply immediately. Passwords are never displayed. Changing the host, scheme or port requires re-entering the password so saved credentials are not sent to a new destination. Block camera Internet access and verify the old firewall is blocked before changing destinations. Console login and private storage paths are server-managed.</p></details>
      <button type="submit" className="primary" disabled={disabled || !dirty}>{busy ? 'Saving connections…' : 'Save connections'}</button>
      {message && <p role="status" className="info-message">{message}</p>}
    </form>}
    {error && <p role="alert" className="error-message">{error}</p>}
    {needsReload && <div className="info-message"><p>The save was rejected or its outcome is uncertain. Reload saved connections before retrying; entered passwords have been discarded.</p><button type="button" disabled={loading} onClick={() => setAttempt(n => n + 1)}>Reload connections</button></div>}
    {!values && !loading && <button type="button" onClick={() => setAttempt(n => n + 1)}>Retry connections</button>}
  </section>
}

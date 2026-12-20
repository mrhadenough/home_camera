import { useEffect, useRef, useState } from 'react'
import type { Session } from './api'

type Network = {
  enabled: boolean; hostname: string | null; active_ipv4: string | null; observed_ipv4: string | null
  state: 'disabled' | 'starting' | 'ready' | 'changed' | 'unavailable' | 'error'
  checked_at: number | null; changed_at: number | null
}
const labels = { disabled: 'Disabled', starting: 'Waiting for watcher', ready: 'Transport current', changed: 'Address change pending', unavailable: 'Discovery unavailable', error: 'Monitoring error' }
function valid(value: unknown): value is Network {
  if (!value || typeof value !== 'object') return false
  const v = value as Record<string, unknown>
  const ip = (x: unknown) => x === null || (typeof x === 'string' && /^\d{1,3}(\.\d{1,3}){3}$/.test(x) && x.split('.').every(n => Number(n) <= 255))
  const stamp = (x: unknown) => x === null || (typeof x === 'number' && Number.isFinite(x) && x >= 0)
  return typeof v.enabled === 'boolean' && (v.hostname === null || (typeof v.hostname === 'string' && /^[a-z0-9][a-z0-9-]*\.local$/.test(v.hostname))) &&
    Object.hasOwn(labels, v.state as string) && ip(v.active_ipv4) && ip(v.observed_ipv4) && stamp(v.checked_at) && stamp(v.changed_at)
}

export default function RouterNetworkStatus({ session, onExpired }: { session: Session; onExpired: () => void }) {
  const [data, setData] = useState<Network>()
  const [error, setError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const expired = useRef(onExpired)
  useEffect(() => { expired.current = onExpired }, [onExpired])
  useEffect(() => {
    let disposed = false, inFlight = false, enabled = true, refreshPending = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let request: AbortController | undefined
    async function load() {
      if (disposed || document.hidden) return
      if (inFlight) { refreshPending = true; return }
      clearTimeout(timer)
      inFlight = true
      request = new AbortController()
      try {
        const response = await fetch('/api/router-network', { credentials: 'same-origin', cache: 'no-store',
          headers: { Accept: 'application/json' }, signal: AbortSignal.any([request.signal, AbortSignal.timeout(8000)]) })
        if (response.status === 401 || (response.status === 403 && session.auth_disabled)) {
          enabled = false
          if (!disposed) expired.current()
          return
        }
        if (response.status === 403) enabled = false
        if (!response.ok) throw new Error()
        const value: unknown = await response.json()
        if (!valid(value)) throw new Error()
        if (!disposed) { setData(value); setError(false); enabled = value.enabled }
      } catch {
        if (!disposed) setError(true)
      } finally {
        inFlight = false
        if (!disposed && enabled && !document.hidden) {
          if (refreshPending) { refreshPending = false; void load() }
          else timer = setTimeout(() => { void load() }, 10000)
        }
      }
    }
    function visibility() {
      clearTimeout(timer)
      if (!document.hidden && enabled) void load()
    }
    document.addEventListener('visibilitychange', visibility)
    void load()
    return () => { disposed = true; clearTimeout(timer); request?.abort(); document.removeEventListener('visibilitychange', visibility) }
  }, [session.csrf_token, session.auth_disabled, attempt])
  return <div className="connection-state" aria-label="Dynamic router monitoring">
    <h3>Router discovery · {error ? 'Status unavailable' : data ? labels[data.state] : 'Checking…'}</h3>
    {error && <p role="status">Router monitoring could not be verified. No working connection or firewall policy is assumed.</p>}
    {data && <>
      <p className="fine">Hostname: <code>{data.hostname ?? 'Not configured'}</code> · Active transport IP: {data.active_ipv4 ?? 'Unknown'} · Observed IP: {data.observed_ipv4 ?? 'Unknown'}</p>
      {data.checked_at !== null && <p className="fine">Last checked: {new Date(data.checked_at * 1000).toLocaleString()}</p>}
      {data.changed_at !== null && <p className="fine">Last address change: {new Date(data.changed_at * 1000).toLocaleString()}</p>}
      {!data.enabled && <div className="fine"><p>Enable the host-side mDNS watcher once on the Linux deployment host to refresh Docker routing automatically; putting .local in a URL alone is not sufficient. On a trusted LAN, explicitly authorize the default esp32-nat-router.local name:</p><code>make camera-monitor-enable MONITOR_ARGS=--trust-mdns</code><p>The installer checks prerequisites and enables a restarting user service. Boot/logout operation also requires the host administrator’s user-manager/linger policy.</p></div>}
    </>}
    <p className="fine">Address changes recreate API and media and can interrupt clips; no camera actions are replayed. mDNS names are unauthenticated. Discovery does not repair numeric-IP firewall rules; verify service restrictions after address changes. Saved form addresses remain the policy identity, not the current routed IP.</p>
    <button type="button" onClick={() => setAttempt(n => n + 1)}>Refresh router monitoring</button>
  </div>
}

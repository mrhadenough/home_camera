import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { Events, FeatureSettings, Session } from './api'

export default function MotionRecording({ session, events, onExpired, onSaved }: {
  session: Session; events?: Events; onExpired: () => void; onSaved: () => void
}) {
  const [settings, setSettings] = useState<FeatureSettings>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const request = useRef<AbortController | null>(null)
  const expired = (e: unknown) => e instanceof ApiError && (e.status === 401 || (!!session.auth_disabled && e.status === 403))
  useEffect(() => {
    const controller = new AbortController()
    request.current = controller
    api.settings(controller.signal).then(data => { if (!controller.signal.aborted) setSettings(data) }).catch(e => {
      if (controller.signal.aborted) return
      if (expired(e)) onExpired()
      else setError('The setting could not be loaded.')
    })
    return () => controller.abort()
  }, [attempt]) // Load on entry and after an unconfirmed change.
  async function toggle(on: boolean) {
    if (!settings || busy) return
    const signal = request.current!.signal
    setBusy(true); setError('')
    try {
      const next = await api.setSettings({ ...settings.values, motion_recording_enabled: on,
        // Turning this off keeps the motion log and manual recording as they were.
        ...(on ? { recording_enabled: true, onvif_events_enabled: true } : {}) }, session.csrf_token, settings.revision, signal)
      if (signal.aborted) return
      setSettings(next); onSaved()
    } catch (e) {
      if (signal.aborted) return
      if (expired(e)) { onExpired(); return }
      setSettings(undefined); setAttempt(n => n + 1) // Show what the server really has.
      setError('The change was not confirmed. Check the switch and try again.')
    } finally { if (!signal.aborted) setBusy(false) }
  }
  const on = !!settings?.values.motion_recording_enabled
  const available = !!settings?.availability.events && !!settings.availability.recording
  const status = !settings ? error ? '' : 'Loading…'
    : !available ? 'Available after the camera is connected.'
      : !on ? 'Off. Turn on to save a clip when the camera sees motion.'
        : events?.motion_recording?.listening ? `On. Records until motion stops, up to ${settings.values.recording_max_seconds} seconds per clip.`
          : events?.subscription === 'unavailable' ? 'On, but the camera is not sending motion right now. Retrying automatically.' : 'On. Connecting to the camera…'
  return <section className="card motion-recording" aria-label="Motion recording">
    <label><span><strong>Record on motion</strong><span className="fine" role="status">{status}</span></span>
      <input type="checkbox" role="switch" aria-label="Record on motion" checked={on} disabled={!settings || busy || (!available && !on)} onChange={event => { void toggle(event.target.checked) }} /></label>
    {on && events?.motion_recording?.last_result === 'unavailable' && <p role="alert" className="error-message">The last motion could not be recorded. Check free space under Settings → Technical details.</p>}
    {error && <p role="alert" className="error-message">{error} {!settings && <button onClick={() => { setError(''); setAttempt(n => n + 1) }}>Retry</button>}</p>}
  </section>
}

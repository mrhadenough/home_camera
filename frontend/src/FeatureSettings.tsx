import { useEffect, useRef, useState } from 'react'
import { api, ApiError, withoutOrphans } from './api'
import type { FeatureSettings as Settings, FeatureValues, Session } from './api'

export default function FeatureSettings({ session, onExpired, onSaved }: {
  session: Session; onExpired: () => void; onSaved: () => void
}) {
  const [settings, setSettings] = useState<Settings>()
  const [values, setValues] = useState<FeatureValues>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [needsReload, setNeedsReload] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const controller = useRef<AbortController | null>(null)
  const saving = useRef(false)
  function failed(e: unknown) {
    if (e instanceof ApiError && (e.status === 401 || (session.auth_disabled && e.status === 403))) onExpired()
    else setError(e instanceof ApiError && e.status === 409
      ? 'Cannot apply settings. Stop any active recording before changing limits, and check server camera/storage setup.'
      : e instanceof Error ? e.message : 'Settings could not be saved.')
  }
  useEffect(() => {
    const request = new AbortController()
    controller.current = request
    setError('')
    api.settings(request.signal).then(data => {
      if (!request.signal.aborted) { setSettings(data); setValues(data.values); setNeedsReload(false) }
    }).catch(e => { if (!request.signal.aborted) failed(e) })
    return () => request.abort()
  }, [attempt]) // Load on entry; never overwrite unsaved edits with background polling.
  function update<K extends keyof FeatureValues>(key: K, value: FeatureValues[K]) {
    if (!values) return
    const next = { ...values, [key]: value }
    // Recording on motion needs both others: turn them on with it, and it off with them.
    if (key === 'motion_recording_enabled' && value) next.recording_enabled = next.onvif_events_enabled = true
    if (key === 'slack_notifications_enabled' && value) next.onvif_events_enabled = true
    setValues(withoutOrphans(next)); setMessage(''); setError('')
  }
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (!values || !settings || saving.current || needsReload) return
    saving.current = true; setBusy(true); setMessage(''); setError('')
    const request = controller.current!
    try {
      const data = await api.setSettings(values, session.csrf_token, settings.revision, request.signal)
      if (!request.signal.aborted) {
        setSettings(data); setValues(data.values); setMessage('Settings saved.'); onSaved()
      }
    } catch (e) {
      if (!request.signal.aborted) {
        setNeedsReload(true)
        failed(e)
      }
    }
    finally { saving.current = false; if (!request.signal.aborted) setBusy(false) }
  }
  const toggles = [
    ['recording_enabled', 'Recording', 'Save clips on this server. Turning this off stops the current clip.', settings?.availability.recording],
    ['onvif_events_enabled', 'Motion history', 'List detected motion under History.', settings?.availability.events],
    ['motion_recording_enabled', 'Record on motion', 'Save a clip automatically when the camera sees motion.', settings?.availability.events && settings?.availability.recording],
  ] as const
  // Pictures and videos leave this server, so each needs its own choice and nothing turns them on.
  const slack = settings?.availability.slack
  const slackToggles = [
    ['slack_notifications_enabled', 'Send notifications', 'A text message with the time of each motion.',
      slack, !settings?.availability.events ? 'Available after the camera is connected.' : 'Set SLACK_BOT_TOKEN and SLACK_CHANNEL_ID on the server first.'],
    ['slack_pictures_enabled', 'Include pictures', 'Adds a camera picture to the message.', slack && values?.slack_notifications_enabled, 'Needs Send notifications.'],
    ['slack_videos_enabled', 'Include videos', 'Adds the clip, without sound, to the message thread when motion ends.',
      slack && values?.slack_notifications_enabled && values.motion_recording_enabled, 'Needs Send notifications and Record on motion.'],
  ] as const
  return <section className="card feature-settings"><div className="card-heading"><h2>Recording and movement</h2></div>
    {!values ? <>{!error && <p role="status">Loading settings…</p>}{error && <><p role="alert" className="error-message">{error}</p><button onClick={() => setAttempt(n => n + 1)}>Retry settings</button></>}</> :
      <form onSubmit={save}>
        <fieldset disabled={busy || needsReload}>
          {toggles.map(([key, label, description, available]) => <div className="feature-toggle" key={key}>
            <label><input type="checkbox" checked={values[key]} disabled={!available && !values[key]} onChange={e => update(key, e.target.checked)} />{label}</label>
            <p className="fine">{description}{!available ? ' Available after the camera is connected.' : ''}</p>
          </div>)}
          <fieldset className="slack-settings" aria-describedby="slack-privacy"><legend>Slack on motion</legend>
            <p className="fine" id="slack-privacy">Pictures and videos are uploaded to Slack, where everyone in the channel can see them. Turning an option off does not delete what was already sent.</p>
            {slackToggles.map(([key, label, description, available, needs]) => <div className="feature-toggle" key={key}>
              <label><input type="checkbox" aria-describedby={`${key}-help`} checked={values[key]} disabled={!available && !values[key]} onChange={e => update(key, e.target.checked)} />{label}</label>
              <p className="fine" id={`${key}-help`}>{description}{!available ? ` ${needs}` : ''}</p>
            </div>)}
          </fieldset>
          <label htmlFor="ptz-speed">Pan & tilt speed</label><input id="ptz-speed" type="range" min="0.1" max="1" step="0.1" value={values.ptz_velocity} disabled={!settings?.availability.ptz} onChange={e => update('ptz_velocity', Number(e.target.value))} /><span className="speed-value">{Math.round(values.ptz_velocity * 100)}%</span>
          <details className="advanced-settings"><summary>Recording limits</summary>
            <p className="fine">Lower storage or retention limits may delete older clips. Stop recording before changing these limits.</p>
            <div className="settings-fields">
              <label>Maximum clip length (seconds)<input type="number" min="1" max="86400" required value={values.recording_max_seconds} onChange={e => update('recording_max_seconds', e.target.valueAsNumber)} /></label>
              <label>Keep recordings (days)<input type="number" min="1" max="3650" required value={values.recording_retention_days} onChange={e => update('recording_retention_days', e.target.valueAsNumber)} /></label>
              <label>Storage budget (MiB)<input type="number" min="1" max="1048576" step="any" required value={values.recording_storage_max_bytes / 1048576} onChange={e => update('recording_storage_max_bytes', Math.round(e.target.valueAsNumber * 1048576))} /></label>
              <label>Minimum free space (MiB)<input type="number" min="0" max="1048576" step="any" required value={values.recording_min_free_bytes / 1048576} onChange={e => update('recording_min_free_bytes', Math.round(e.target.valueAsNumber * 1048576))} /></label>
            </div>
          </details>
          <button type="submit" className="primary" disabled={JSON.stringify(values) === JSON.stringify(settings?.values)}>{busy ? 'Saving…' : 'Save settings'}</button>
        </fieldset>
        {message && <p role="status" className="info-message">{message}</p>}
        {error && <p role="alert" className="error-message">{error}</p>}
        {needsReload && <div className="info-message"><p>Settings may have changed on the server. Reload before making another change.</p><button type="button" onClick={() => setAttempt(n => n + 1)}>Reload settings</button></div>}
      </form>}
  </section>
}

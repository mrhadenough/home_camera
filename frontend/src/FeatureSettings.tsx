import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { api, ApiError, withoutOrphans } from './api'
import type { Events, FeatureSettings as Settings, FeatureValues, Session, SlackProblem } from './api'

const slackProblems: Record<SlackProblem, string> = {
  not_in_channel: 'Invite the app to the Slack channel with /invite.',
  channel_not_found: 'Slack cannot find the channel. Check SLACK_CHANNEL_ID and invite the app to the channel.',
  missing_scope: 'The Slack app needs the chat:write and files:write scopes. Add them, then reinstall the app.',
  invalid_auth: 'Slack refused the token. Check SLACK_BOT_TOKEN.',
  unreachable: 'Slack could not be reached, so the last message was not sent.',
  rejected: 'Slack did not accept the last message.',
  no_snapshot: 'The last message was sent without a picture.',
  no_video: 'The last video could not be sent. The clip may still be in History.',
}
const limitKeys = ['recording_max_seconds', 'recording_retention_days', 'recording_storage_max_bytes', 'recording_min_free_bytes'] as const
type Limits = Pick<FeatureValues, typeof limitKeys[number]>
type Area = 'motion' | 'recording' | 'limits' | 'ptz'
const pick = (values: FeatureValues): Limits => Object.fromEntries(limitKeys.map(k => [k, values[k]])) as Limits
const MiB = 1048576

function Switch({ id, label, help, checked, disabled, onChange, nested, live }: {
  id: string; label: string; help: ReactNode; checked: boolean; disabled: boolean; onChange: (on: boolean) => void; nested?: boolean; live?: boolean
}) {
  return <div className={nested ? 'setting-switch nested' : 'setting-switch'}>
    <label htmlFor={id}><strong id={`${id}-label`}>{label}</strong><span className="fine" id={`${id}-help`} role={live ? 'status' : undefined}>{help}</span></label>
    <input id={id} type="checkbox" role="switch" aria-labelledby={`${id}-label`} aria-describedby={`${id}-help`} checked={checked} disabled={disabled} onChange={e => onChange(e.target.checked)} />
  </div>
}

/** Motion, recording and pan/tilt settings. Switches and the speed save at once; limits save with their button. */
export default function FeatureSettings({ session, events, onExpired, onSaved }: {
  session: Session; events?: Events; onExpired: () => void; onSaved: () => void
}) {
  const [settings, setSettings] = useState<Settings>()
  const [limits, setLimits] = useState<Limits>()
  const [speed, setSpeed] = useState<number>()
  const [busy, setBusy] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [error, setError] = useState<{ area: Area; text: string }>()
  const [saved, setSaved] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const controller = useRef<AbortController | null>(null)
  const keepLimits = useRef(false)
  const expired = (e: unknown) => e instanceof ApiError && (e.status === 401 || (!!session.auth_disabled && e.status === 403))
  useEffect(() => {
    const request = new AbortController()
    controller.current = request
    setLoadError('')
    api.settings(request.signal).then(data => {
      if (request.signal.aborted) return
      setSettings(data); setSpeed(data.values.ptz_velocity)
      if (!keepLimits.current) setLimits(pick(data.values))
      keepLimits.current = false; setBusy(false)
    }).catch(e => {
      if (request.signal.aborted) return
      if (expired(e)) onExpired()
      else setLoadError(e instanceof Error ? e.message : 'Settings could not be loaded.')
    })
    return () => request.abort()
  }, [attempt]) // Load on entry and after an unconfirmed change; never overwrite edits with background polling.
  async function change(values: Partial<FeatureValues>, area: Area) {
    if (!settings || busy) return
    const signal = controller.current!.signal
    setBusy(true); setError(undefined); setSaved(false)
    try {
      const next = await api.setSettings(withoutOrphans({ ...settings.values, ...values }), session.csrf_token, settings.revision, signal)
      if (signal.aborted) return
      setSettings(next); setBusy(false); onSaved()
      if (area === 'limits') { setLimits(pick(next.values)); setSaved(true) }
    } catch (e) {
      if (signal.aborted) return
      if (expired(e)) { onExpired(); return }
      setError({ area, text: e instanceof ApiError && e.status === 409
        ? area === 'limits' ? 'Stop the current recording, then save the limits again.' : 'This needs camera or storage setup on the server.'
        : area === 'limits' ? 'The limits were not confirmed. Check them and save again.' : 'The change was not confirmed. Check the switch and try again.' })
      keepLimits.current = area === 'limits'
      setAttempt(n => n + 1) // Stay busy and show what the server really has.
    }
  }
  // Speed saves shortly after the slider stops moving.
  useEffect(() => {
    if (!settings || busy || speed === undefined || speed === settings.values.ptz_velocity) return
    const timer = setTimeout(() => { void change({ ptz_velocity: speed }, 'ptz') }, 400)
    return () => clearTimeout(timer)
  }, [speed, busy, settings])

  if (!settings || !limits || speed === undefined || loadError) return <section className="card feature-settings">
    {loadError ? <><p role="alert" className="error-message">{loadError}</p><button onClick={() => setAttempt(n => n + 1)}>Retry settings</button></> : <p role="status">Loading settings…</p>}
  </section>

  const v = settings.values, a = settings.availability
  const problem = (area: Area) => error?.area === area && <p role="alert" className="error-message">{error.text}</p>
  const noCamera = 'Available after the camera is connected.'
  // Record a clip needs the motion history and saved recordings: turn them on with it.
  const record = (on: boolean) => change({ motion_recording_enabled: on, ...(on ? { recording_enabled: true, onvif_events_enabled: true } : {}) }, 'motion')
  const notify = (on: boolean) => change({ slack_notifications_enabled: on, ...(on ? { onvif_events_enabled: true } : {}) }, 'motion')
  const recordAvailable = a.events && a.recording
  const recordHelp = !recordAvailable ? noCamera
    : !v.motion_recording_enabled ? 'Saves a clip on this server while motion lasts.'
      : events?.motion_recording?.listening ? `On. Records until motion stops, up to ${v.recording_max_seconds} seconds per clip.`
        : events?.subscription === 'unavailable' ? 'On, but the camera is not sending motion right now. Retrying automatically.' : 'On. Connecting to the camera…'
  const slackHelp = !a.events ? noCamera : !a.slack ? 'Set SLACK_BOT_TOKEN and SLACK_CHANNEL_ID on the server first.'
    : 'Posts a message to the Slack channel each time motion starts.'
  const slackProblem = v.slack_notifications_enabled && events?.slack?.last_error
  const limitsChanged = limitKeys.some(k => limits[k] !== v[k])
  return <>
    <section className="card feature-settings" aria-labelledby="motion-heading">
      <div className="card-heading"><h2 id="motion-heading">When the camera sees motion</h2></div>
      <Switch id="motion-history" label="Add to motion history" checked={v.onvif_events_enabled} disabled={busy || (!a.events && !v.onvif_events_enabled)}
        help={a.events ? 'Lists each motion under History. Needed by the options below.' : noCamera} onChange={on => change({ onvif_events_enabled: on }, 'motion')} />
      <Switch id="motion-record" label="Record a clip" live checked={v.motion_recording_enabled} disabled={busy || (!recordAvailable && !v.motion_recording_enabled)}
        help={recordHelp} onChange={on => { void record(on) }} />
      {v.motion_recording_enabled && events?.motion_recording?.last_result === 'unavailable' && <p role="alert" className="error-message">The last motion could not be recorded. Check free space under Technical details.</p>}
      <Switch id="motion-slack" label="Send a Slack message" checked={v.slack_notifications_enabled} disabled={busy || ((!a.events || !a.slack) && !v.slack_notifications_enabled)}
        help={slackHelp} onChange={on => { void notify(on) }} />
      {v.slack_notifications_enabled && <div className="slack-extras">
        <p className="fine">Pictures and videos are uploaded to Slack, where everyone in the channel can see them. Turning an option off does not delete what was already sent.</p>
        <Switch id="slack-pictures" nested label="Include a picture" checked={v.slack_pictures_enabled} disabled={busy}
          help="Adds a camera picture to the message." onChange={on => change({ slack_pictures_enabled: on }, 'motion')} />
        <Switch id="slack-videos" nested label="Include the video" checked={v.slack_videos_enabled} disabled={busy || (!v.motion_recording_enabled && !v.slack_videos_enabled)}
          help={v.motion_recording_enabled ? 'Adds the clip, without sound, to the message thread when motion ends.' : 'Turn on Record a clip to send videos.'}
          onChange={on => change({ slack_videos_enabled: on }, 'motion')} />
      </div>}
      {slackProblem && <p role="alert" className="error-message">{slackProblems[slackProblem]}</p>}
      {problem('motion')}
    </section>

    <section className="card feature-settings" aria-labelledby="recording-heading">
      <div className="card-heading"><h2 id="recording-heading">Recording</h2></div>
      <Switch id="recording-enabled" label="Save recordings on this server" checked={v.recording_enabled} disabled={busy || (!a.recording && !v.recording_enabled)}
        help={!a.recording ? noCamera : v.recording_enabled ? 'Used by the record button on Live and by motion clips. Turning this off stops the current clip.'
          : 'Off. The record button on Live and motion clips are unavailable.'}
        onChange={on => change({ recording_enabled: on }, 'recording')} />
      {problem('recording')}
      <form onSubmit={event => { event.preventDefault(); if (limitsChanged) void change(limits, 'limits') }}>
        <fieldset disabled={busy}><legend>Limits</legend>
          <p className="fine">Lower storage or retention limits may delete older clips. Stop recording before changing them.</p>
          <div className="settings-fields">
            <label>Maximum clip length (seconds)<input type="number" min="1" max="86400" required value={limits.recording_max_seconds} onChange={e => { setLimits({ ...limits, recording_max_seconds: e.target.valueAsNumber }); setSaved(false) }} /></label>
            <label>Keep recordings (days)<input type="number" min="1" max="3650" required value={limits.recording_retention_days} onChange={e => { setLimits({ ...limits, recording_retention_days: e.target.valueAsNumber }); setSaved(false) }} /></label>
            <label>Storage budget (MiB)<input type="number" min="1" max="1048576" step="any" required value={limits.recording_storage_max_bytes / MiB} onChange={e => { setLimits({ ...limits, recording_storage_max_bytes: Math.round(e.target.valueAsNumber * MiB) }); setSaved(false) }} /></label>
            <label>Minimum free space (MiB)<input type="number" min="0" max="1048576" step="any" required value={limits.recording_min_free_bytes / MiB} onChange={e => { setLimits({ ...limits, recording_min_free_bytes: Math.round(e.target.valueAsNumber * MiB) }); setSaved(false) }} /></label>
          </div>
          <button type="submit" className="primary" disabled={!limitsChanged}>{busy && limitsChanged ? 'Saving…' : 'Save limits'}</button>
        </fieldset>
        {saved && <p role="status" className="info-message">Limits saved.</p>}
        {problem('limits')}
      </form>
    </section>

    <section className="card feature-settings" aria-labelledby="ptz-heading">
      <div className="card-heading"><h2 id="ptz-heading">Pan and tilt</h2></div>
      <label htmlFor="ptz-speed">Movement speed</label>
      <div className="speed-row"><input id="ptz-speed" type="range" min="0.1" max="1" step="0.1" value={speed} disabled={!a.ptz} onChange={e => setSpeed(Number(e.target.value))} />
        <span className="speed-value">{Math.round(speed * 100)}%</span></div>
      {!a.ptz && <p className="fine">{noCamera}</p>}
      {problem('ptz')}
    </section>
  </>
}

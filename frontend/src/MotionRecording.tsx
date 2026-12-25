import { useEffect, useRef, useState } from 'react'
import { api, ApiError, withoutOrphans } from './api'
import type { Events, FeatureSettings, FeatureValues, Session, SlackProblem } from './api'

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
  async function change(values: Partial<FeatureValues>) {
    if (!settings || busy) return
    const signal = request.current!.signal
    setBusy(true); setError('')
    try {
      const next = await api.setSettings(withoutOrphans({ ...settings.values, ...values }), session.csrf_token, settings.revision, signal)
      if (signal.aborted) return
      setSettings(next); onSaved()
    } catch (e) {
      if (signal.aborted) return
      if (expired(e)) { onExpired(); return }
      setSettings(undefined); setAttempt(n => n + 1) // Show what the server really has.
      setError('The change was not confirmed. Check the switch and try again.')
    } finally { if (!signal.aborted) setBusy(false) }
  }
  // Turning a switch off keeps the motion log and manual recording as they were.
  const toggle = (on: boolean) => change({ motion_recording_enabled: on, ...(on ? { recording_enabled: true, onvif_events_enabled: true } : {}) })
  const toggleSlack = (on: boolean) => change({ slack_notifications_enabled: on, ...(on ? { onvif_events_enabled: true } : {}) })
  // TEMPORARY: Slack test button. Remove with api.slackTest and POST /api/slack-test.
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState('')
  async function testSlack() {
    const signal = request.current!.signal
    setTesting(true); setTestResult('Sending…')
    try {
      const { error: problem } = await api.slackTest(session.csrf_token, signal)
      if (!signal.aborted) setTestResult(problem ? slackProblems[problem] : 'Sent. Check the Slack channel.')
    } catch (e) {
      if (signal.aborted) return
      if (expired(e)) { onExpired(); return }
      setTestResult('The test was not confirmed. Check the Slack channel before trying again.')
    } finally { if (!signal.aborted) setTesting(false) }
  }
  const slackOn = !!settings?.values.slack_notifications_enabled
  const slackAvailable = !!settings?.availability.slack
  const slackProblem = slackOn && events?.slack?.last_error
  const slackSends = ['a message', settings?.values.slack_pictures_enabled && 'a picture', settings?.values.slack_videos_enabled && 'a video'].filter(Boolean)
    .join(', ').replace(/, ([^,]*)$/, ' and $1')
  const slackStatus = !settings ? '' : !settings.availability.events ? 'Available after the camera is connected.'
    : !slackAvailable ? 'Set SLACK_BOT_TOKEN and SLACK_CHANNEL_ID on the server first.'
      : slackOn ? `On. Sends ${slackSends} for each motion. Choose pictures and videos in Settings.` : 'Off. Turn on to send a text message to Slack. Pictures and videos are separate choices in Settings.'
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
    <label><span><strong>Notify in Slack on motion</strong><span className="fine" id="slack-status">{slackStatus}</span></span>
      <input type="checkbox" role="switch" aria-label="Notify in Slack on motion" aria-describedby="slack-status" checked={slackOn} disabled={!settings || busy || (!slackAvailable && !slackOn)} onChange={event => { void toggleSlack(event.target.checked) }} /></label>
    {slackAvailable && <p><button type="button" disabled={testing} onClick={() => { void testSlack() }}>Send test message</button> <span className="fine" aria-live="polite">{testResult}</span></p>}
    {slackProblem && <p role="alert" className="error-message">{slackProblems[slackProblem]}</p>}
    {error && <p role="alert" className="error-message">{error} {!settings && <button onClick={() => { setError(''); setAttempt(n => n + 1) }}>Retry</button>}</p>}
  </section>
}

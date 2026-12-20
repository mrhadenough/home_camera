import { useState } from 'react'
import type { Events } from './api'

export const subscriptionLabel = (state?: Events['subscription']) => ({
  not_configured: 'Not configured', connecting: 'Connecting', subscribed: 'Subscribed', unavailable: 'Unavailable',
})[state ?? 'unavailable']

const motionResult = {
  started: 'Clip start requested; check recording history for completion.',
  busy: 'Motion received while another clip was active; no clip was queued.',
  disabled: 'Motion received while recording was disabled.',
  unavailable: 'Motion received, but the recorder was unavailable. Check storage and recording tools.',
}


export default function EventHistory({ data, loading, onRefresh }: {
  data?: Events; loading: boolean; onRefresh: () => void
}) {
  const [kind, setKind] = useState('all')
  const items = data?.items.filter(item => kind === 'all' || item.kind === kind) ?? []
  const motion = data?.motion_recording
  return <section className="card" aria-labelledby="event-history-heading">
    <div className="card-heading"><h2 id="event-history-heading">Motion events</h2><span className="subtle-label">{subscriptionLabel(data?.subscription)}</span></div>
    <p className="fine">Native ONVIF notifications only. A subscribed connection is not proof that this firmware delivers motion events. Events do not arm recording or move the camera. When separately armed on the server, motion notifications may trigger clips independently of PTZ and person detection.</p>
    {data && (data.subscription === 'unavailable' || data.subscription === 'connecting') && <p role="status" className="error-message">{data.subscription === 'connecting' ? 'Connecting to the camera event service.' : 'The camera event service is unavailable.'} Previous notifications are history, not proof of a working connection. Check the router address and the separate ONVIF event port.</p>}
    {motion && <div role="status"><p><strong>Motion clips: {!motion.enabled ? 'Off' : motion.listening ? 'Listening for motion' : 'Armed, but not listening'}</strong></p><p className="fine">{motion.last_result ? motionResult[motion.last_result] : 'No motion clip trigger has been handled since events were enabled in this API process.'}</p></div>}
    <div className="recording-filters"><label>Event kind<select value={kind} onChange={event => setKind(event.target.value)}><option value="all">All topics</option><option value="motion">Motion</option><option value="other">Other / unrecognized</option></select></label><button disabled={loading} onClick={onRefresh}>Refresh events</button></div>
    {data?.last_event_at != null && <p className="fine">Last event received: {new Date(data.last_event_at * 1000).toLocaleString()}</p>}
    {!items.length ? <div className="empty-state"><h3>{!data ? loading ? 'Loading events…' : 'Events unavailable' : 'No events to show'}</h3><p>{!data ? 'Event history could not be verified.' : data.subscription === 'not_configured' ? 'An event subscription has not been configured.' : data.subscription === 'unavailable' ? 'Event subscription unavailable. Previously received history is retained; no current motion state is assumed.' : 'No matching native notifications have been received.'}</p></div> : <ul className="recording-list">{items.map(item => <li key={item.id}>
      <strong>{item.kind === 'motion' ? 'Motion' : 'Other topic'} · {item.state}</strong>
      <p><time dateTime={new Date(item.received_at * 1000).toISOString()}>{new Date(item.received_at * 1000).toLocaleString()}</time> · Server received</p>
      <p className="fine">Topic: <code>{item.topic}</code></p>
      {item.device_at && <p className="fine">Camera-reported time: {new Date(item.device_at).toLocaleString()}</p>}
    </li>)}</ul>}
    <p className="fine">History refresh is manual, not camera polling. Active/inactive are reported event states, not object coordinates or a tracking status. A notification is not proof of a captured clip; check recording history. Pre-roll is not provided.</p>
  </section>
}

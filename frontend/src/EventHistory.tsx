import { useState } from 'react'
import type { Events } from './api'

export const subscriptionLabel = (state?: Events['subscription']) => ({
  not_configured: 'Not configured', connecting: 'Connecting', subscribed: 'Subscribed', unavailable: 'Unavailable',
})[state ?? 'unavailable']

export default function EventHistory({ data, loading, onRefresh }: {
  data?: Events; loading: boolean; onRefresh: () => void
}) {
  const [kind, setKind] = useState('all')
  const items = data?.items.filter(item => kind === 'all' || item.kind === kind) ?? []
  return <section className="card" aria-labelledby="event-history-heading">
    <div className="card-heading"><h2 id="event-history-heading">Motion events</h2><span className="subtle-label">{subscriptionLabel(data?.subscription)}</span></div>
    <p className="fine">Native ONVIF notifications only. A subscribed connection is not proof that this firmware delivers motion events. Events do not arm recording or move the camera. When separately armed on the server, motion notifications may trigger clips independently of PTZ and person detection.</p>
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

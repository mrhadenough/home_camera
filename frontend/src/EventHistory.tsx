import type { CameraEvent, Events } from './api'

export const subscriptionLabel = (state?: Events['subscription']) => ({
  not_configured: 'Not configured', connecting: 'Connecting', subscribed: 'Subscribed', unavailable: 'Unavailable',
})[state ?? 'unavailable']

// The camera repeats "active" about once a second. People think of that as one motion.
// Keep equal to MOTION_GAP_SECONDS in backend/camera_console/recordings.py.
const GAP_SECONDS = 10
export function motions(items: CameraEvent[]) {
  const result: { id: string; start: number; end: number }[] = []
  for (const item of items.filter(event => event.kind === 'motion').sort((a, b) => a.received_at - b.received_at)) {
    const last = result.at(-1)
    if (last && item.received_at - last.end <= GAP_SECONDS) last.end = item.received_at
    else if (item.state === 'active') result.push({ id: item.id, start: item.received_at, end: item.received_at })
  }
  return result.reverse()
}

export default function EventHistory({ data, loading }: { data?: Events; loading: boolean }) {
  const found = motions(data?.items ?? [])
  return <details className="card motion-log"><summary>Motion log{data ? ` (${found.length})` : ''}</summary>
    {!found.length ? <p className="fine">{!data ? loading ? 'Loading…' : 'The motion log is unavailable.'
      : data.subscription === 'not_configured' ? 'Motion detection is off.' : 'No motion seen yet.'}</p>
      : <ul className="recording-list">{found.map(item => <li key={item.id}>
        <time dateTime={new Date(item.start * 1000).toISOString()}>{new Date(item.start * 1000).toLocaleString()}</time> <span className="fine">· {Math.max(1, Math.round(item.end - item.start))} sec</span>
      </li>)}</ul>}
  </details>
}

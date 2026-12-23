import { useState } from 'react'
import type { ConnectionCheck, ConnectionStatus, Events, System } from './api'

const symbols = { ok: '✓', error: '!', waiting: '…', unknown: '?', optional: '−' }
const shortTitles: Record<string, string> = { configuration: 'Setup', discovery: 'Discovery', credentials: 'Account', video: 'Video', control: 'Pan & tilt', storage: 'Storage', recording: 'Motion clips', events: 'Events' }
const labels = { ok: 'Ready', error: 'Needs attention', waiting: 'Checking / waiting', unknown: 'Not verified', optional: 'Optional' }

export function focusSetting(field: string) {
  const input = document.getElementById(`connection-${field}`)
  if (!input) return
  let parent = input.parentElement
  while (parent) {
    if (parent instanceof HTMLDetailsElement) parent.open = true
    parent = parent.parentElement
  }
  input.focus()
  input.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
}

export default function SetupChecklist({ data, loading, error, retryable, onRefresh, system, events }: {
  data?: ConnectionStatus; loading: boolean; error?: string; retryable?: boolean; onRefresh: () => void; system?: System; events?: Events
}) {
  const [selected, setSelected] = useState<string>()
  const checks: ConnectionCheck[] = data?.checks ?? [
    { id: 'configuration', title: 'Camera setup', status: error ? 'unknown' : 'waiting', detail: error ? retryable === false ? error : 'Connection checks are unavailable. Retrying automatically.' : 'Checking saved settings and the active camera automatically…', fields: [] },
  ]
  const extra = [
    { id: 'storage', title: 'Storage', status: system?.storage.configured ? 'ok' : 'optional', detail: 'Optional for live video. Recording storage is managed on the server.', fields: [] },
    { id: 'recording', title: 'Motion clips', status: system?.recording_armed ? 'ok' : 'optional', detail: 'Optional for live video. Enable Server recording, ONVIF motion events and Record on motion below to save motion clips.', fields: [] },
    { id: 'events', title: 'Motion events', status: events?.subscription === 'subscribed' ? 'ok' : events?.subscription === 'unavailable' ? 'unknown' : 'optional', detail: 'Optional for live video. Motion event delivery is separate from the video connection.', fields: [] },
  ] as const
  const all = [...checks, ...extra]
  const firstProblem = checks.find(c => c.status === 'error')
  const active = all.find(c => c.id === selected) ?? firstProblem ?? checks.find(c => c.status !== 'ok' && c.status !== 'optional') ?? checks[0]
  return <section className="setup-checklist" aria-label="Setup checklist">
    <div className="checklist-heading"><h2>Connection checklist</h2><button type="button" className="text-button" onClick={onRefresh} disabled={loading}>{loading ? 'Checking…' : 'Check again'}</button></div>
    <ul>{all.map(check => <li key={check.id}><button type="button" className={`check-item check-${check.status}`} aria-label={`${check.title}: ${labels[check.status]}`} aria-pressed={active.id === check.id} title={check.detail} onClick={() => { setSelected(check.id); if (check.fields[0]) focusSetting(check.fields[0]) }}><span className="check-symbol" aria-hidden="true">{symbols[check.status]}</span><span>{shortTitles[check.id] ?? check.title}</span></button></li>)}</ul>
    <p className={`checklist-next check-${active.status}`} role="status"><strong>{active.title}: </strong>{active.detail}{active.fields.length > 0 && <button className="text-button" onClick={() => focusSetting(active.fields[0])}>Show input ↓</button>}</p>
    {error && <details><summary>Connection check error</summary><p className="fine">{error}</p></details>}
  </section>
}

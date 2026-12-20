import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import EventHistory from './EventHistory'
import { api } from './api'
import type { CameraEvent, Events } from './api'
import { response } from './test-fixtures'

const event: CameraEvent = { id: 'a'.repeat(32), kind: 'motion', state: 'active', topic: 'RuleEngine/CellMotionDetector/Motion', received_at: 1700000000, device_at: '2023-11-14T22:13:20Z' }
const data: Events = { items: [event], subscription: 'subscribed', last_event_at: event.received_at }

describe('native event history', () => {
  it('labels actual subscription health and source without assuming clips or tracking', async () => {
    const user = userEvent.setup(), refresh = vi.fn()
    render(<EventHistory data={{ ...data, items: [event, { ...event, id: 'b'.repeat(32), kind: 'other', state: 'unknown', topic: 'OtherTopic' }] }} loading={false} onRefresh={refresh} />)
    expect(screen.getByText('Subscribed')).toBeInTheDocument()
    expect(screen.getByText('Motion · active')).toBeInTheDocument()
    expect(screen.getByText('Other topic · unknown')).toBeInTheDocument()
    expect(screen.getByText(/Events do not arm recording or move the camera/)).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Event kind'), 'motion')
    expect(screen.queryByText('Other topic · unknown')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Refresh events' }))
    expect(refresh).toHaveBeenCalledOnce()
  })

  it('retains previous notifications during subscription loss and never renders raw server errors', () => {
    render(<EventHistory data={{ ...data, subscription: 'unavailable', message: 'secret camera response' }} loading={false} onRefresh={vi.fn()} />)
    expect(screen.getByText('Unavailable')).toBeInTheDocument()
    expect(screen.getByText('Motion · active')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('secret')
  })

  it.each(['not_configured', 'connecting', 'subscribed', 'unavailable'] as const)('shows a truthful empty %s state', subscription => {
    render(<EventHistory data={{ items: [], subscription }} loading={false} onRefresh={vi.fn()} />)
    expect(screen.getByText('No events to show')).toBeInTheDocument()
    expect(screen.queryByText('Motion · active')).not.toBeInTheDocument()
  })

  it.each([
    { ...event, kind: 'person' }, { ...event, state: 'tracking' }, { ...event, topic: 'x'.repeat(513) },
    { ...event, topic: 'line\nbreak' }, { ...event, received_at: -1 }, { ...event, device_at: 'invalid' }, { ...event, id: '../secret' },
  ])('rejects malformed or inferred events %j', async value => {
    vi.stubGlobal('fetch', vi.fn(async () => response({ items: [value], subscription: 'subscribed' })))
    await expect(api.events()).rejects.toThrow('does not match')
  })

  it('accepts native events and the disabled legacy response but rejects duplicate IDs', async () => {
    const fetch = vi.fn(async () => response(data))
    vi.stubGlobal('fetch', fetch)
    await expect(api.events()).resolves.toMatchObject(data)
    fetch.mockResolvedValueOnce(response({ items: [], subscription: 'not_configured' }))
    await expect(api.events()).resolves.toEqual({ items: [], subscription: 'not_configured' })
    fetch.mockResolvedValueOnce(response({ ...data, items: [event, event] }))
    await expect(api.events()).rejects.toThrow('does not match')
  })

  it('distinguishes armed but disconnected motion recording from ready storage', () => {
    render(<EventHistory data={{ ...data, subscription: 'unavailable', motion_recording: { enabled: true, listening: false, last_result: null } }} loading={false} onRefresh={vi.fn()} />)
    expect(screen.getByText('Motion clips: Armed, but not listening')).toBeInTheDocument()
    expect(screen.getByText(/Previous notifications are history/)).toBeInTheDocument()
    expect(screen.getByText('Motion · active')).toBeInTheDocument()
    expect(screen.getByText(/No motion clip trigger/)).toBeInTheDocument()
  })

  it.each([
    ['started', 'Clip start requested'], ['busy', 'another clip was active'],
    ['unavailable', 'the recorder was unavailable'], ['disabled', 'recording was disabled'],
  ] as const)('shows a safe last motion trigger result: %s', (last_result, label) => {
    render(<EventHistory data={{ ...data, motion_recording: { enabled: true, listening: true, last_result } }} loading={false} onRefresh={vi.fn()} />)
    expect(screen.getByText('Motion clips: Listening for motion')).toBeInTheDocument()
    expect(screen.getByText(new RegExp(label))).toBeInTheDocument()
  })

  it.each([
    { enabled: 'true', listening: false, last_result: null },
    { enabled: false, listening: true, last_result: null },
    { enabled: true, listening: true, last_result: 'raw secret error' },
  ])('rejects malformed motion recorder diagnostics', async motion_recording => {
    vi.stubGlobal('fetch', vi.fn(async () => response({ ...data, motion_recording })))
    await expect(api.events()).rejects.toThrow('does not match')
  })

})
